"""VR session logger — records router intermediates, OGB SPS inputs,
to per-session JSONL files for later analysis.

Design lock: see docs/SESSION_LOGGING.md. The short version:

* Sealed engine — `SessionLogger` takes/returns primitives only. The
  controller facade ferries data in and out; nothing Qt or routing-
  specific lives in here.
* The hot path (router tick) calls `log_motor`, `log_ogb`,
  from the routing thread. These just append to an
  in-memory queue; a dedicated worker thread serialises to JSON and
  writes to disk. The router never blocks on I/O.
* OGB change-diff happens *inside* the worker (single-threaded
  access to the diff state), so callers always pass the full current
  OGB snapshot — they don't track previous state.
* Back-pressure: if the queue grows past `_QUEUE_HIGH_WATER` the
  logger drops the oldest events in a batch and emits a `dropped`
  marker. Better than OOM if disk can't keep up at 90 Hz.
* Size limit (`set_size_limit`, Settings -> Sessions -> Keep at most):
  a recording is written in parts of a tenth of the limit, each a
  complete session file of its own, and as each part starts the oldest
  files go so the folder stays under the limit. All on the worker.
"""

import json
import os
import queue
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional


# Module-level tunables — exposed for tests to override.
FLUSH_INTERVAL_S = 1.0
QUEUE_HIGH_WATER = 10000          # ~110 ms of 90 Hz × ~10 motors
DROP_BATCH_SIZE = 1000            # how many to drop at once when over high-water
OGB_SNAPSHOT_INTERVAL_S = 30.0    # periodic full snapshot for replay correctness
FLOAT_DECIMALS = 4
WORKER_JOIN_TIMEOUT_S = 5.0
SESSION_FILE_PREFIX = "session_"
SESSION_FILE_SUFFIX = ".jsonl"
# With a size limit: a part is this share of it, never under PART_MIN_BYTES,
# so the folder keeps between nine and ten tenths of the limit.
PARTS_PER_LIMIT = 10
PART_MIN_BYTES = 64 * 1024 * 1024
# Text mode writes "\n" as os.linesep: a part's size is counted, not stat'd.
_NEWLINE_BYTES = len(os.linesep)


def part_bytes_for(max_total_bytes: int) -> int:
    """How big each part of a recording gets under a size limit."""
    return max(PART_MIN_BYTES, int(max_total_bytes) // PARTS_PER_LIMIT)


# Sentinel for "key not present in previous snapshot". A dedicated object
# (not None) so it can't collide with an OGB value that's legitimately
# None or False.
_MISSING = object()


def _values_differ(a: Any, b: Any) -> bool:
    """True if `a` and `b` represent meaningfully-different OGB values.

    Floats compare with a tiny tolerance so the change-diff doesn't
    spam events on imperceptible float jitter from VRChat's
    contact-receiver values. Booleans + strings compare exactly."""
    if a is _MISSING:
        return True
    if isinstance(a, float) and isinstance(b, (float, int)):
        try:
            return abs(float(a) - float(b)) > 1e-4
        except (TypeError, ValueError):
            return True
    if isinstance(b, float) and isinstance(a, (float, int)):
        try:
            return abs(float(a) - float(b)) > 1e-4
        except (TypeError, ValueError):
            return True
    return a != b


def ogb_diff(prev: Dict[str, Any], curr: Dict[str, Any]) -> Dict[str, Any]:
    """Pure function: return only the keys whose values differ from
    `prev`. Keys missing from `curr` are not reported as deleted —
    there's no representation for that in the schema, and OGB keys
    don't typically vanish mid-session."""
    out: Dict[str, Any] = {}
    for k, v in curr.items():
        old = prev.get(k, _MISSING)
        if _values_differ(old, v):
            out[k] = v
    return out


def _raw_value(value: Any) -> Any:
    """A packet's value for a `raw` line: floats keep six decimals (a
    separation in metres to the micrometre), everything else as is."""
    if isinstance(value, float):
        return round(value, 6) if value == value and abs(value) != float("inf")             else str(value)
    if isinstance(value, (bool, int, str)) or value is None:
        return value
    return str(value)


class SessionLogger:
    """Append-only JSONL session writer. One instance per app process;
    `start()` opens a new session file, `stop()` closes it. Multiple
    sessions over the lifetime of one process is supported."""

    def __init__(self, sessions_dir):
        self._dir = Path(sessions_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        # Transition lock (only held during start / stop). Hot-path
        # log_* methods read `_running` without locking — see class
        # docstring for race-condition analysis.
        self._lock = threading.Lock()
        self._queue: "queue.Queue[Dict[str, Any]]" = queue.Queue()
        self._worker: Optional[threading.Thread] = None
        self._stop_signal = threading.Event()
        self._file = None
        self._session_id: Optional[str] = None
        self._session_path: Optional[Path] = None
        self._started_at_unix: Optional[float] = None
        # Hot-path-readable; set under lock by start/stop. A stale True
        # read just causes one extra enqueue (drained on stop); a stale
        # False read just drops one event. Both are harmless.
        self._running = False
        # Counters owned by the worker thread.
        self._event_count = 0
        self._dropped_count = 0
        # OGB change-diff state — only the worker thread touches these.
        self._ogb_prev: Dict[str, Any] = {}
        self._ogb_last_full_snapshot_t_ms: float = -1e18
        # Size limit (None: none). The cap is read at every part change;
        # the part size is fixed when a recording starts, so stepping the
        # setting through small values can't cut a running recording short.
        self._max_total_bytes: Optional[int] = None
        self._part_bytes: Optional[int] = None
        # () -> (values, types) or None, called on the worker as a part
        # starts: the avatar's contacts at that moment (see set_part_preamble).
        self._part_preamble = None
        # The part being written -- owned by the worker while running.
        self._part = 1
        self._part_of: Optional[str] = None     # the first part's id
        self._part_offset_ms = 0.0              # session clock at its start
        self._part_started_unix: Optional[float] = None
        self._part_written = 0                  # bytes
        self._part_events = 0
        self._part_dropped = 0
        self._header_base: Dict[str, Any] = {}
        # Motor lines are written only when a motor's values change (a
        # motor holds its last line's values until its next one). The
        # values last queued per motor -- the routing thread's own; emptied
        # (so every motor is written afresh) when events are dropped.
        self._motor_prev: Dict[Any, tuple] = {}
        # The last line written per motor -- the worker's: written again at
        # the top of each part, so a part knows every motor's state.
        self._motor_state: Dict[Any, Dict[str, Any]] = {}

    # ---- properties ----

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def current_session(self) -> Optional[Dict[str, Any]]:
        """Live state for the UI. Returns None when no session is open."""
        if not self._running or self._session_id is None:
            return None
        try:
            size = os.path.getsize(self._session_path) if self._session_path else 0
        except OSError:
            size = 0
        started = self._started_at_unix or time.time()
        return {
            # The part being written (the whole recording without a limit);
            # the duration and counts are the whole recording's.
            "id": self._session_id,
            "path": str(self._session_path) if self._session_path else "",
            "started_at_unix": started,
            "duration_s": max(0.0, time.time() - started),
            "event_count": self._event_count,
            "dropped_count": self._dropped_count,
            "file_size_bytes": size,
            "part": self._part,
        }

    # ---- size limit ----

    def set_size_limit(self, max_total_bytes: Optional[int]) -> None:
        """Keep the sessions folder under `max_total_bytes` (None or 0: no
        limit). Takes effect at the next part of a running recording; a
        recording started without a limit is written in one piece."""
        try:
            cap = int(max_total_bytes or 0)
        except (TypeError, ValueError):
            cap = 0
        self._max_total_bytes = cap if cap > 0 else None

    def set_part_preamble(self, fn) -> None:
        """`fn()` returns `(values, types)` of the avatar's contact
        parameters, or None: written at the top of every part after the
        first, so each part replays on its own -- the avatar's constants
        (DepthRadius, LengthMult2 ...) never come as packets. Runs on the
        writer thread; it must not block."""
        self._part_preamble = fn

    # ---- lifecycle ----

    def start(self, metadata: Optional[Dict[str, Any]] = None) -> str:
        """Open a new session file, write the header, spawn the worker.
        Returns the session id (filename stem, no extension).

        Raises RuntimeError if a session is already running. The caller
        is expected to `stop()` before starting another."""
        with self._lock:
            if self._running:
                raise RuntimeError("Session already running — call stop() first")
            now = datetime.now()
            base_id = SESSION_FILE_PREFIX + now.strftime("%Y-%m-%d_%H-%M-%S")
            session_id = base_id
            file_path = self._dir / (session_id + SESSION_FILE_SUFFIX)
            # Same-second restart collision: bump a numeric suffix until
            # we find a free name. The wall-clock format gives 1 s
            # resolution so a quick app restart can otherwise collide.
            suffix = 1
            while file_path.exists():
                session_id = f"{base_id}_{suffix}"
                file_path = self._dir / (session_id + SESSION_FILE_SUFFIX)
                suffix += 1
            self._file = open(file_path, "w", encoding="utf-8")
            self._session_id = session_id
            self._session_path = file_path
            self._started_at_unix = time.time()
            self._event_count = 0
            self._dropped_count = 0
            self._ogb_prev = {}
            self._ogb_last_full_snapshot_t_ms = -1e18
            cap = self._max_total_bytes
            self._part_bytes = part_bytes_for(cap) if cap else None
            self._part = 1
            self._part_of = session_id
            self._part_offset_ms = 0.0
            self._part_started_unix = self._started_at_unix
            self._part_written = 0
            self._part_events = 0
            self._part_dropped = 0
            self._motor_prev = {}
            self._motor_state = {}
            # Drain any stale events left over from a prior session
            # (shouldn't happen in normal flow, defensive against
            # crash-recovery scenarios).
            self._drain_queue_silently()
            header = {
                "type": "header",
                # 2: motor rows gained a `contact` column. `out` became the
                # toy's drive value when the global strength moved into the
                # chain's Output stage, so schema-1 `out` and schema-2 `out`
                # are not the same quantity — the version is how a reader
                # tells them apart.
                # 3: a motor line only when that motor's values change; the
                # motor holds them until its next line (schema 2 wrote every
                # motor every tick, 99.6 % of a night repeated zeros).
                "schema": 3,
                "motor_lines": "on_change",
                "started_at": now.isoformat(timespec="seconds"),
                "started_at_unix": self._started_at_unix,
            }
            if metadata:
                # Merge metadata onto the header. Defensive copy so the
                # caller's dict can't mutate our written record.
                for k, v in metadata.items():
                    if k not in ("type", "schema", "started_at", "started_at_unix",
                                 "part", "part_of"):
                        header[k] = v
            self._header_base = dict(header)
            if self._part_bytes:
                header["part"] = 1
            self._write_line(header)
            self._file.flush()
            self._stop_signal.clear()
            self._worker = threading.Thread(
                target=self._worker_loop, daemon=True, name="SessionLoggerWriter"
            )
            self._running = True
            self._worker.start()
            return session_id

    def stop(self) -> None:
        """Signal the worker to drain, wait for it, write the footer,
        close the file. Idempotent — calling twice is a no-op."""
        with self._lock:
            if not self._running:
                return
            self._running = False
            worker = self._worker
            self._stop_signal.set()
        # Outside the lock: wait for worker to drain everything queued
        # before stop() was called.
        if worker is not None:
            worker.join(timeout=WORKER_JOIN_TIMEOUT_S)
        # Footer + close happen after the worker has stopped so we
        # know nothing else is writing to the file.
        with self._lock:
            try:
                footer = self._footer()
                if self._file is not None:
                    self._file.write(json.dumps(footer) + "\n")
                    self._file.flush()
                    self._file.close()
            except Exception:
                pass
            self._file = None
            self._worker = None
            self._session_id = None
            self._session_path = None
            self._started_at_unix = None

    # ---- hot-path log_* methods ----

    def log_motor(self, t_ms: float, device: str, motor: int,
                  d_raw: float, s_raw: float,
                  d_shaped: float, s_shaped: float,
                  mixed: float, out: float,
                  contact: float = 0.0) -> None:
        """One motor's per-tick chain snapshot.

        `out` is the value the toy was driven with — it carries the global
        strength and the motor's output band, so it is NOT comparable
        between two recordings made at different strength settings.
        `contact` is the same tick one stage earlier (pre-gain,
        pre-strength, pre-band): the strength- and calibration-independent
        signal, in the same frame of reference as d_raw..mixed. Optional
        so the six-field call still works.

        Written only when the motor's values (as recorded, to
        FLOAT_DECIMALS) differ from its last line: it holds those until
        its next line. An unchanged tick costs a tuple and a compare."""
        if not self._running:
            return
        values = (
            round(float(d_raw),    FLOAT_DECIMALS),
            round(float(s_raw),    FLOAT_DECIMALS),
            round(float(d_shaped), FLOAT_DECIMALS),
            round(float(s_shaped), FLOAT_DECIMALS),
            round(float(mixed),    FLOAT_DECIMALS),
            round(float(out),      FLOAT_DECIMALS),
            round(float(contact),  FLOAT_DECIMALS),
        )
        key = (str(device), int(motor))
        prev = self._motor_prev
        if prev.get(key) == values:
            return
        prev[key] = values
        event = {
            "type":     "motor",
            "t_ms":     round(float(t_ms), 1),
            "device":   key[0],
            "motor":    key[1],
            "d_raw":    values[0],
            "s_raw":    values[1],
            "d_shaped": values[2],
            "s_shaped": values[3],
            "mixed":    values[4],
            "out":      values[5],
            "contact":  values[6],
        }
        self._enqueue(event)

    def log_ogb(self, t_ms: float, current_ogb_snapshot: Dict[str, Any]) -> None:
        """Pass the *full current OGB-param snapshot*; the logger does
        change-diff internally so callers don't track previous state."""
        if not self._running or not current_ogb_snapshot:
            return
        # Wrap in an internal-type envelope so the worker can route it
        # through the diff machinery before writing.
        self._enqueue({
            "_internal_type": "ogb_raw_snapshot",
            "t_ms":           round(float(t_ms), 1),
            "snapshot":       dict(current_ogb_snapshot),
        })

    def log_raw(self, t_ms: float, address: str, value: Any) -> None:
        """One contact packet exactly as it arrived (debug recording:
        Settings -> Sessions -> Record raw contacts). `address` is VRChat's
        own name, before any renaming; `t_ms` to the hundredth, so the
        order and spacing of one frame's messages survive."""
        if not self._running:
            return
        self._enqueue({
            "type": "raw",
            "t_ms": round(float(t_ms), 2),
            "a":    str(address),
            "v":    _raw_value(value),
        })

    def log_raw_snapshot(self, t_ms: float, params: Dict[str, Any],
                         types: Dict[str, str], source: str) -> None:
        """The avatar's contact parameters at once -- `source` "oscquery"
        when an avatar loaded (VRChat's names), "store" when recording
        started with one already loaded (OGP's stored names). The
        constants among them (DepthRadius, LengthMult2 ...) never come as
        packets, so a replay needs this."""
        if not self._running:
            return
        self._enqueue({
            "type":   "raw_snapshot",
            "t_ms":   round(float(t_ms), 2),
            "source": str(source),
            "params": {str(k): _raw_value(v) for k, v in params.items()},
            "types":  {str(k): str(v) for k, v in (types or {}).items()},
        })

    # ---- internal ----

    def _enqueue(self, event: Dict[str, Any]) -> None:
        """Back-pressure aware enqueue. If the queue is above the
        high-water mark, drop a batch of oldest events and record a
        `dropped` marker so the user can see the loss in the file."""
        if self._queue.qsize() > QUEUE_HIGH_WATER:
            dropped = 0
            try:
                for _ in range(DROP_BATCH_SIZE):
                    self._queue.get_nowait()
                    dropped += 1
            except queue.Empty:
                pass
            if dropped:
                self._queue.put_nowait({
                    "_internal_type": "dropped_marker",
                    "count":          dropped,
                })
                # A dropped motor line would leave its motor's last state
                # wrong in the file: write every motor afresh from here.
                self._motor_prev = {}
        try:
            self._queue.put_nowait(event)
        except queue.Full:
            # The default Queue is unbounded so this can't happen in
            # practice; left explicit for defensiveness.
            pass

    def _drain_queue_silently(self) -> None:
        try:
            while True:
                self._queue.get_nowait()
        except queue.Empty:
            return

    def _worker_loop(self) -> None:
        """Single-threaded drain loop. Owns all writes to self._file
        and all mutations of _ogb_prev / _event_count / _dropped_count,
        and the parts and pruning of a size limit."""
        last_flush = time.time()
        self._prune_for_room()
        while True:
            try:
                event = self._queue.get(timeout=0.1)
            except queue.Empty:
                event = None
            if event is not None:
                self._process_event(event)
                if self._part_bytes and self._part_written >= self._part_bytes:
                    self._next_part()
            now = time.time()
            if now - last_flush >= FLUSH_INTERVAL_S:
                try:
                    if self._file is not None:
                        self._file.flush()
                except OSError:
                    pass
                last_flush = now
            if self._stop_signal.is_set() and self._queue.empty():
                # Final flush before exit so the footer write in stop()
                # has clean state to land into.
                try:
                    if self._file is not None:
                        self._file.flush()
                except OSError:
                    pass
                return

    def _process_event(self, event: Dict[str, Any]) -> None:
        internal = event.pop("_internal_type", None)
        if self._part_offset_ms and "t_ms" in event:
            # Each part keeps time from its own start, as a session does.
            # One stamped a moment before the part began reads as 0.
            try:
                event["t_ms"] = max(0.0, round(
                    float(event["t_ms"]) - self._part_offset_ms, 2))
            except (TypeError, ValueError):
                pass
        if internal == "ogb_raw_snapshot":
            self._handle_ogb_raw(event["t_ms"], event["snapshot"])
            return
        if internal == "dropped_marker":
            self._dropped_count += int(event.get("count", 0))
            self._part_dropped += int(event.get("count", 0))
            self._write_line({
                "type":  "dropped",
                "count": int(event.get("count", 0)),
            })
            return
        if event.get("type") == "motor":
            self._motor_state[(event.get("device"), event.get("motor"))] = event
        self._write_line(event)

    def _handle_ogb_raw(self, t_ms: float, snapshot: Dict[str, Any]) -> None:
        # Periodic full snapshot so a viewer can seek to any time-point
        # without replaying every delta from session start.
        elapsed_ms_since_full = t_ms - self._ogb_last_full_snapshot_t_ms
        if elapsed_ms_since_full >= (OGB_SNAPSHOT_INTERVAL_S * 1000.0):
            self._ogb_last_full_snapshot_t_ms = t_ms
            self._ogb_prev = dict(snapshot)
            self._write_line({
                "type":   "ogb_snapshot",
                "t_ms":   t_ms,
                "params": dict(snapshot),
            })
            return
        diff = ogb_diff(self._ogb_prev, snapshot)
        if diff:
            # Update prev only with the changed keys' new values —
            # missing-from-curr keys stay as-is in prev so a transient
            # OGB dropout doesn't trigger a "change" event when the
            # key reappears.
            for k, v in diff.items():
                self._ogb_prev[k] = v
            self._write_line({
                "type":   "ogb",
                "t_ms":   t_ms,
                "params": diff,
            })

    def _write_line(self, event: Dict[str, Any]) -> None:
        if self._file is None:
            return
        try:
            line = json.dumps(event)
            self._file.write(line + "\n")
            self._event_count += 1
            self._part_events += 1
            # json.dumps writes ASCII only, so characters are bytes.
            self._part_written += len(line) + _NEWLINE_BYTES
        except Exception:
            pass

    def _footer(self) -> Dict[str, Any]:
        """The closing line of the part being written (the whole session
        without a size limit)."""
        now = time.time()
        started = self._part_started_unix or self._started_at_unix
        return {
            "type": "footer",
            "ended_at": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            "ended_at_unix": now,
            "duration_s": now - started if started else 0.0,
            "event_count": self._part_events,
            "dropped_count": self._part_dropped,
        }

    def _next_part(self) -> None:
        """Close the part being written and go on in a new file -- a whole
        session file of its own: a header (the recording's, plus `part` and
        `part_of`), the avatar's contacts as a `raw_snapshot`, a full OGB
        snapshot on its first OGB line, times from its own start. Then
        make room under the size limit. Worker thread only."""
        part = self._part + 1
        part_id = f"{self._part_of}_part{part}"
        path = self._dir / (part_id + SESSION_FILE_SUFFIX)
        try:
            new_file = open(path, "w", encoding="utf-8")
        except OSError:
            # Can't open another file: go on in this one, without parts.
            self._part_bytes = None
            return
        footer = self._footer()
        footer["continues"] = part_id
        try:
            self._file.write(json.dumps(footer) + "\n")
            self._file.close()
        except Exception:
            pass
        now = time.time()
        self._file = new_file
        self._session_id = part_id
        self._session_path = path
        self._part = part
        self._part_started_unix = now
        self._part_offset_ms = (now - (self._started_at_unix or now)) * 1000.0
        self._part_written = 0
        self._part_events = 0
        self._part_dropped = 0
        self._ogb_prev = {}
        self._ogb_last_full_snapshot_t_ms = -1e18
        header = dict(self._header_base)
        header.update({
            "started_at": datetime.fromtimestamp(now).isoformat(timespec="seconds"),
            "started_at_unix": now,
            "part": part,
            "part_of": self._part_of,
        })
        self._write_line(header)
        snapshot = None
        if self._part_preamble is not None:
            try:
                snapshot = self._part_preamble()
            except Exception:
                snapshot = None
        if snapshot:
            values, types = snapshot
            self._write_line({
                "type":   "raw_snapshot",
                "t_ms":   0.0,
                "source": "store",
                "params": {str(k): _raw_value(v) for k, v in values.items()},
                "types":  {str(k): str(v) for k, v in (types or {}).items()},
            })
        # Every motor's state as the part begins: its lines come only on
        # change, so an idle motor would otherwise never appear in it.
        for state in list(self._motor_state.values()):
            line = dict(state)
            line["t_ms"] = 0.0
            self._write_line(line)
        try:
            self._file.flush()
        except OSError:
            pass
        self._prune_for_room()

    def _prune_for_room(self) -> None:
        """Under a size limit: the oldest files go until the folder plus
        one whole part fits, so it never grows past the limit. The part
        being written is never one of them."""
        cap = self._max_total_bytes
        if not cap or self._session_path is None:
            return
        room = self._part_bytes or 0
        try:
            SessionLogger.prune_to_size(self._dir, max(0, cap - room),
                                        keep=(self._session_path.name,))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Static library — no engine state needed, just disk operations.
    # ------------------------------------------------------------------

    @staticmethod
    def list_sessions(sessions_dir) -> List[Dict[str, Any]]:
        """Return one dict per session file in `sessions_dir`, newest
        first. Each dict has id / path / size_bytes / mtime_unix plus
        whatever header + footer fields are parseable from the file
        (started_at, duration_s, event_count, profile, etc.)."""
        d = Path(sessions_dir)
        if not d.is_dir():
            return []
        out: List[Dict[str, Any]] = []
        for f in d.glob(f"{SESSION_FILE_PREFIX}*{SESSION_FILE_SUFFIX}"):
            try:
                stat = f.stat()
            except OSError:
                continue
            entry: Dict[str, Any] = {
                "id":         f.stem,
                "path":       str(f),
                "size_bytes": stat.st_size,
                "mtime_unix": stat.st_mtime,
            }
            entry.update(SessionLogger._parse_session_metadata(f))
            out.append(entry)
        out.sort(key=lambda e: e.get("mtime_unix", 0.0), reverse=True)
        return out

    @staticmethod
    def _parse_session_metadata(path: Path) -> Dict[str, Any]:
        """Pull header + footer fields from a JSONL session file. Header
        is the first line (cheap); footer is the last line (we tail the
        file from the end to avoid reading the whole motor stream just
        to display a file list)."""
        meta: Dict[str, Any] = {}
        try:
            with open(path, "r", encoding="utf-8") as f:
                first = f.readline()
                if first:
                    try:
                        h = json.loads(first)
                        if isinstance(h, dict) and h.get("type") == "header":
                            for k in ("started_at", "started_at_unix",
                                       "profile", "avatar_name", "router_hz",
                                       "raw_contacts", "app_version"):
                                if k in h:
                                    meta[k] = h[k]
                    except json.JSONDecodeError:
                        pass
            # Tail the file for the footer. 4KB is plenty for one JSON line.
            try:
                size = path.stat().st_size
                with open(path, "rb") as f:
                    f.seek(max(0, size - 4096))
                    tail = f.read().decode("utf-8", errors="ignore")
                last_nonempty = ""
                for line in tail.splitlines():
                    if line.strip():
                        last_nonempty = line
                if last_nonempty:
                    try:
                        footer = json.loads(last_nonempty)
                        if isinstance(footer, dict) and footer.get("type") == "footer":
                            for k in ("ended_at", "ended_at_unix",
                                       "duration_s", "event_count",
                                       "dropped_count"):
                                if k in footer:
                                    meta[k] = footer[k]
                    except json.JSONDecodeError:
                        pass
            except OSError:
                pass
        except OSError:
            pass
        return meta

    @staticmethod
    def delete_session(sessions_dir, session_id: str) -> bool:
        """Remove a single session file by id. Returns True if a file
        was deleted, False if no matching file existed."""
        path = Path(sessions_dir) / (str(session_id) + SESSION_FILE_SUFFIX)
        if not path.exists():
            return False
        try:
            path.unlink()
            return True
        except OSError:
            return False

    @staticmethod
    def delete_all_sessions(sessions_dir) -> int:
        """Remove every session file. Returns the number deleted."""
        d = Path(sessions_dir)
        if not d.is_dir():
            return 0
        n = 0
        for f in d.glob(f"{SESSION_FILE_PREFIX}*{SESSION_FILE_SUFFIX}"):
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
        return n

    @staticmethod
    def prune(sessions_dir, keep_n: int) -> int:
        """Keep the `keep_n` newest session files (by mtime); delete the
        rest. Returns the number deleted. No-op when fewer files exist
        than the limit."""
        d = Path(sessions_dir)
        if not d.is_dir() or keep_n < 0:
            return 0
        try:
            files = list(d.glob(f"{SESSION_FILE_PREFIX}*{SESSION_FILE_SUFFIX}"))
        except OSError:
            return 0
        if len(files) <= keep_n:
            return 0
        try:
            files.sort(key=lambda p: p.stat().st_mtime)
        except OSError:
            return 0
        to_delete = files[: len(files) - keep_n]
        n = 0
        for f in to_delete:
            try:
                f.unlink()
                n += 1
            except OSError:
                pass
        return n

    @staticmethod
    def prune_to_size(sessions_dir, max_bytes: int, keep=()) -> int:
        """Delete the oldest session files (by mtime) until all of them
        together take at most `max_bytes`; never one named in `keep` (file
        names). Returns the number deleted."""
        d = Path(sessions_dir)
        if not d.is_dir():
            return 0
        keep_names = {str(k) for k in keep}
        total = 0
        candidates = []
        try:
            files = list(d.glob(f"{SESSION_FILE_PREFIX}*{SESSION_FILE_SUFFIX}"))
        except OSError:
            return 0
        for f in files:
            try:
                st = f.stat()
            except OSError:
                continue
            total += st.st_size
            if f.name not in keep_names:
                candidates.append((st.st_mtime, f.name, st.st_size, f))
        candidates.sort()
        n = 0
        for _mtime, _name, size, f in candidates:
            if total <= max_bytes:
                break
            try:
                f.unlink()
            except OSError:
                continue
            total -= size
            n += 1
        return n
