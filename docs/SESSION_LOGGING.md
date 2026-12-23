# Session Logging — design lock

VR sessions are recorded to disk so the user can analyze them later
and tune profile parameters with confidence ("did Speed actually
fire on that contact?", "is my Depth curve clipping at low input?").

This document locks the decisions for that feature. It exists so
future-you can reason about the on-disk format and the data flow
without re-reading the engine code.

## Scope

What gets logged, per the user's call:

* **Router intermediates** — per motor, each router tick on which they
  changed (schema 3; schema 2 every tick): the same six values the Tune
  view streams (`d_raw`, `s_raw`, `d_shaped`, `s_shaped`, `mixed`, `out`)
  plus `contact`.
* **OGB SPS inputs** — the raw `OGB/Orf/...` and `OGB/Pen/...`
  parameters from `parameter_store`. With change-diff to avoid
  re-logging every unchanged key every tick.

Not in scope (v1):

* Per-toy commands actually sent over Buttplug. The router's `out`
  is what becomes the toy command after the per-toy intensity %
  multiplier in the engine; the engine layer's quantization is
  hardware-specific. Recording the engine boundary is a fine
  follow-up but isn't needed for parameter tuning.
* Mic / camera / world state. None of it crosses the OSC boundary
  this app cares about.
* Anything sensitive that isn't already in `parameter_store` or
  the router. The logger is a read-only observer of state we
  already have in memory.

## Rate

Logger writes at the **router tick rate** — currently 90 Hz default,
configurable via `router_poll_rate_hz`. No separate `log_hz`
setting; the logger inherits whatever cadence the user picked for
routing. This gives the highest possible resolution at no extra
sample-aliasing cost (the values were freshly computed for that
tick anyway).

Implication (schema 2, every motor every tick): a 2-hour session with
4 active motors and a full vest loaded weighed around **~875 MB** raw
JSONL, and a night at home 1.34 GB an hour -- 99.6 % of it motor lines
repeating zeros for 17 motors. Since schema 3 (2026-11-28) a motor line
is written only when that motor's values change, so an idle motor costs
nothing; see `motor` below.

If file size becomes a problem in practice, the cheapest follow-up
is gzip-rotation on session stop (`.jsonl` → `.jsonl.gz`). Both
Python and pandas read gzipped JSONL transparently. Out of scope
for v1.

## File format

One JSONL file per session, line-delimited JSON. Append-only,
human-readable, opens in any text editor, trivially loaded by
`pandas.read_json(path, lines=True)`.

Filename: `session_YYYY-MM-DD_HH-MM-SS.jsonl`. The timestamp is
local wall-clock time at session start (matches the user's intuition
when scanning a folder list).

Event types, in encounter order:

### `header` — first line, written at start

```jsonc
{
  "type":              "header",
  "schema":            2,
  "started_at":        "2026-05-23T14:30:00",
  "started_at_unix":   1747834200.123,
  "avatar_id":         "avtr_xxx",          // null if unknown
  "avatar_name":       "...",                // null if unknown
  "profile":           "Default",
  "router_hz":         90,
  "toys": [
    {"name": "Lovense Hush", "motor_count": 1, "motor_kinds": ["vibrate"]}
  ]
}
```

### `motor` — one event per motor whose values changed this tick

**Schema 3 (2026-11-28): a line only on change.** A motor's line is
written when any of its values, as recorded (4 decimals), differs from its
last line; the motor **holds those values until its next line**. Every
motor gets a line when a recording starts (its first tick), every part
of a size-limited recording opens with each motor's last line at
`t_ms` 0, and after a `dropped` marker every motor is written afresh. So
"how long did it run" is time between lines, never a count of lines
(`tools/contact_debug.py` weighs by time). The header says
`"motor_lines": "on_change"`. Schema 2 files have a line every tick.

```jsonc
{
  "type":     "motor",
  "t_ms":     1234,                    // ms since session start
  "device":   "Lovense Hush",
  "motor":    0,
  "d_raw":    0.7,
  "s_raw":    0.0,
  "d_shaped": 0.7,
  "s_shaped": 0.0,
  "mixed":    0.7,
  "out":      0.65,
  "contact":  0.7
}
```

Floats rounded to 4 decimals to keep file size bounded without
losing useful precision (mixer inputs are 0-1, three decimals is the
toy's quantization step, the fourth is safety margin).

**`out` vs `contact` (schema 2).** They are the two ends of the chain's
Output stage and a recording wants both:

* **`out`** — what the toy was actually driven with. Carries the merge,
  the per-chain output gain, the global **strength** slider and the
  motor's output **band**. Not comparable between two recordings made at
  different strength settings, or on differently-calibrated hardware.
* **`contact`** — the same tick one stage earlier: post-wake, post-zero-cut,
  post-smoothing, post-anti-stuck, but pre-gain/strength/band. The
  strength- and calibration-independent signal, and the only one in the
  same frame of reference as the `d_raw`…`mixed` columns beside it. Use
  this when comparing sessions.

**Schema 1 files:** `out` there is a *pre-strength* merged chain value —
strength was applied at dispatch back then, not inside the chain — so it
is closer to schema 2's `contact` than to its `out`. There is no
`contact` column. Check the header's `schema` before comparing across
recordings; the app does not migrate old logs.

### `ogb` — per tick, only changed keys since last log

```jsonc
{
  "type":   "ogb",
  "t_ms":   1234,
  "params": {
    "OGB/Orf/Boob/TouchSelf":      0.6,
    "OGB/Orf/Boob/TouchSelfClose": true
  }
}
```

Most OGB params are mostly unchanged across ticks. Logging only the
delta keeps the file size down by an order of magnitude versus a
full snapshot every tick.

To allow a future viewer to seek to any time-point cleanly, the
logger also emits a **full OGB snapshot** every ~30 seconds (a
`type: "ogb_snapshot"` event with every current OGB param). Cheap
in the streaming case, makes random-access loading possible.

### `raw` / `raw_snapshot` — Record raw contacts (debug)

With Settings → Sessions → **Record raw contacts** on (2026-11-13, for
chasing the SPS 3 bug), a recording session also keeps every contact
packet exactly as it arrived, from the parameter store's tap
(`store.set_contact_tap`, on the OSC thread, queue only):

```jsonc
{ "type": "raw", "t_ms": 1234.56, "a": "OGB/Socket/Booty/DepthOthers", "v": 0.412 }
```

`a` is VRChat's own name before any renaming (SPS 3's `Socket` / `Plug`,
`VFH/...`), `t_ms` to the hundredth so one frame's messages keep their
order and spacing, floats to six decimals. Kept: everything starting
`OGB` (zones, `OGB/Enabled`, `OGB_ENABLED`, `OGB/HapticsDisabled`,
versions), `VFH/`, `TPS_Internal/`, and `avatar/change`. Each avatar load
(and the start of recording, with whatever is already loaded) writes the
avatar's matching parameters at once -- the constants among them
(`DepthRadius`, `LengthMult2` ...) never arrive as packets:

```jsonc
{ "type": "raw_snapshot", "t_ms": 0.0, "source": "oscquery" | "store",
  "params": { "OGB/Socket/Booty/DepthRadius": 0.31, ... },
  "types":  { "OGB/Socket/Booty/DepthRadius": "f", ... } }
```

The OSC Inspector page's **Debug recording** card does all of it with one
button (`start_debug_recording`: logging and raw contacts on, a session
started -- or the contacts added to one already running; the button
again stops it), for "record this, look at it later".

`source` "store" means OGP's stored names (already renamed). The header
says `"raw_contacts": true` and the `app_version` that recorded it.
`tools/contact_debug.py` reads such a file without the app (see its
docstring).

### `footer` — last line, flushed on stop

```jsonc
{
  "type":         "footer",
  "ended_at":     "2026-05-23T15:30:01",
  "ended_at_unix":1747837801.456,
  "duration_s":   3601.3,
  "event_count":  8421342
}
```

If the app crashes mid-session there's no footer; a viewer should
treat the absence as "session ended abruptly" and report the last
`t_ms` it saw as the effective end time.

## Storage

* Folder: `%APPDATA%/OscGoesPurrr/sessions/` (Windows). Same root
  as the rest of the per-user state (`profiles.json`,
  `app_settings.json`, etc.). Added to `settings/_paths.py`
  alongside the other constants.
* Per-session file lives in that folder verbatim — no
  per-session subdirectory.
* No external compression for v1.

## Retention

* Settings field `retention: int` (default 20) — the maximum number
  of session files kept on disk.
* Pruning runs **on each session start** (not on app shutdown — that
  path is unreliable; not on a timer — wasted work). Order: by file
  mtime, oldest first.
* Pruning runs even if the user has session logging disabled, so
  toggling it on/off doesn't surface stale files.
* A "Delete all" button in the UI clears the entire folder
  (confirmation dialog so the user can't fat-finger it).

### Size limit (2026-11-28, for long debug recordings)

* Settings field `max_total_gb: int` (default **0 = no limit**, so
  nothing changes for anyone who doesn't set it) — Settings → Sessions →
  *Keep at most*. While set it **replaces** the file count.
* A recording is written in **parts** of a tenth of the limit
  (`session_logger.part_bytes_for`, never under 64 MB): the first part is
  the session's own file, the next ones `<first id>_part2`, `_part3` ….
  Each part is a whole session file — its header is the recording's with
  `"part": n` and `"part_of": "<first id>"`, a `raw_snapshot` (`source`
  `"store"`) of the avatar's contacts follows when raw contacts are on,
  its first OGB line is a full snapshot, `t_ms` runs from the part's own
  start (`started_at_unix` + `t_ms` is still wall time), and its footer
  says `"continues": "<next id>"`. So replay, the Sessions list and
  `tools/contact_debug.py` take a part like any session.
* As a recording starts and as each part begins, the writer thread
  deletes the oldest files (by mtime) until the folder plus one whole part
  fits — the folder never grows past the limit and keeps nine to ten
  tenths of it. The part being written is never deleted.
* The part size is fixed when a recording starts; a changed limit decides
  what's kept from the next part on. A recording started without a limit
  stays one file (so stepping the box up from *No limit* through 1 GB
  can't prune anything mid-recording).
* Size: schema 2 grew ~1.34 GB an hour at home (17 motors x 120 Hz,
  99.6 % repeated zero motor lines). With motor lines on change
  (schema 3) an idle night is a few MB an hour; two real nights with SPS
  contacts thinned the same way came to ~80 and ~45 MB an hour. The
  worst case is a packed club with Record raw contacts on: ~3,100
  packets/s ≈ 0.9 GB/h, so 10 GB holds ~10 h of that and days of
  anything else.

## Concurrency

The router tick is the hot path — it must never block on disk I/O.

Design:

* `SessionLogger.start()` opens the file and spawns a worker thread
  that drains an in-memory queue.
* `SessionLogger.log_motor / log_ogb` from the
  routing thread just append to the queue (cheap, lock-protected).
* The worker drains the queue, serialises to JSONL, writes to disk.
  Flushes periodically (every ~1 s) so a crash doesn't lose the
  last few minutes.
* `SessionLogger.stop()` signals the worker to drain, writes the
  footer, and joins.
* If the queue grows past a high-water mark (back-pressure: disk
  too slow for the router rate), the logger drops the oldest
  events in the queue and emits a `type: "dropped"` event with a
  count. Better to lose a few sample ticks than to OOM.

## Settings schema

A new `settings/sessions.py` with `SessionSettingsManager`. JSON
schema:

```jsonc
{
  "enabled":    false,        // master toggle; opt-in
  "auto_start": false,        // start a session on app launch?
  "retention":  20,           // max files kept on disk
  "raw_contacts": false,      // debug: also record raw packets (see above)
  "max_total_gb": 0           // size limit, 0 = none (see Retention)
}
```

`log_hz` is **deliberately absent** — logging always runs at the
router rate.

## Engine API

```python
class SessionLogger:
    def __init__(self, sessions_dir: Path): ...

    def start(self, metadata: dict) -> str:
        """Open a new session file, write the header, spawn worker.
        Returns the session id (the timestamped filename stem)."""

    def stop(self) -> None:
        """Drain queue, write footer, close file. Idempotent."""

    def log_motor(self, t_ms: float, device: str, motor: int,
                  d_raw, s_raw, d_shaped, s_shaped, mixed, out): ...

    def log_ogb(self, t_ms: float, params: Dict[str, Any]) -> None:
        """`params` is the *full current OGB-key snapshot*; the
        logger handles change-diff internally so callers don't have
        to track previous state."""

    @property
    def is_running(self) -> bool: ...

    @property
    def current_session(self) -> Optional[dict]:
        """Live state for the UI: {id, started_at, duration_s,
        event_count, file_size_bytes}."""

    # Library queries (file system, not engine state)
    @staticmethod
    def list_sessions(sessions_dir: Path) -> List[dict]: ...

    @staticmethod
    def delete_session(sessions_dir: Path, session_id: str) -> None: ...

    @staticmethod
    def delete_all_sessions(sessions_dir: Path) -> int: ...

    @staticmethod
    def prune(sessions_dir: Path, keep_n: int) -> int: ...
```

All public methods take/return primitives (paths, dicts, lists of
str / int / float). The engine is a sealed box — no Qt, no
controller, no settings-manager reference inside. The controller
facade is responsible for ferrying primitives in and out.

## Router integration

One new hook on `motor_router`, mirroring the pattern of the existing
Tune subscription:

```python
# motor_router.py
def set_session_broadcast(callback):
    """Subscribe to *every* motor's intermediates per tick.
    Distinct from the Tune subscription which is per-motor.
    `callback(device_name, motor_idx, intermediates_dict)`.
    None disables."""
```

OGB params are polled by the controller's routing tick, which already
calls `parameter_store.snapshot()` — the logger just receives the
existing snapshot.

## Cuts

| Cut | Scope |
|---|---|
| 1 | Lock decisions in this file (you are here). |
| 2 | `SessionLogger` engine + `SessionSettingsManager` + tests. Dead code, no router/UI integration. |
| 3 | Router hooks + `SessionsFacade` + main-loop wiring + OGB snapshot poll. |
| 4 | Sessions tab UI in Settings view. |
| 5 | Session **replay**: OGB-stream playback through the live router + Replay card in the Sessions tab. |

An in-app data *viewer* (tables / plots of the logged values) is still
**not** in scope. JSONL files are easy to load in pandas / Excel for now.

## Replay

Session **replay** is implemented (Cut 5). It reconstructs the full OGB
parameter state at every logged time-point (`session_replay.load_frames`
folds the snapshot + change-diff deltas back into complete frames) and
feeds those recorded contacts back through the **live router** at the
recorded cadence (optionally time-scaled ×0.5–×4). While replaying:

* Live VRChat OSC input is **paused** at the `parameter_store` choke
  point (`set_input_locked`), so a stray packet or a present partner
  can't fight the replayed motion.
* The routing pipeline turns the replayed contacts into output exactly
  as if they were live — output follows the **current mode, master
  scale, and per-motor chain settings**, which is the whole point: you
  re-tune modes / chains against real captured motion with no partner
  present. The Off mode still means silence.
* On stop (or when the recording ends) live input is unlocked and the
  replayed contacts are zeroed so nothing latches.

A recording with raw lines replays those instead, from the first one on:
packets that arrived within `RAW_BURST_MS` make one frame, fed through
the store's whole input path (`store.replay_packets` /
`replay_snapshot` -- renaming, SPS 3 plug lengths, zone discovery), so a
change to any of it can be tried on the very recording that showed a bug.
OnEnter edges are not counted during any replay.

Driven by `controllers/replay_facade.py` (`ReplayFacade`), with the
Replay card living in the Sessions tab (`ui/views/sessions.py`). This is
playback of the OGB *stream*, distinct from the still-out-of-scope in-app
data viewer above.

## Open questions deferred

* **gzip rotation on stop** — defer until file size becomes painful.
* **In-app data viewer** — defer; replay of the OGB stream (Cut 5)
  covers feel-tuning, but tables / plots of the raw logged values remain
  out of scope.
* **Logging the engine boundary (post-quantization Buttplug commands)**
  — interesting for hardware-specific debugging, but not for profile
  tuning. Defer.
* **Compressing OGB events further** (delta encoding floats, etc.)
  — current change-diff is already a big saving; revisit if needed.
