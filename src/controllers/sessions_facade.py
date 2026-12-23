"""Session-logger controller facade.

Mixin: owns the `SessionLogger` engine + `SessionSettingsManager`,
exposes start/stop/list/delete to the UI, and adapts the routing-
thread broadcast callbacks into the engine's primitive log_* calls.

Wiring contract (see docs/SESSION_LOGGING.md):

* `__init__` of OscGoesPurrrApp calls `_session_init_components()`
  once, before the routing tick starts.
* The routing tick calls `_session_sample_tick()` every tick while
  a session is recording — that's what feeds the OGB-param
  stream. The motor stream is pushed automatically
  by the `motor_router.set_session_broadcast(...)` callback the
  facade registers on start.
* `quit_app()` calls `stop_session_logging()` so the footer lands.
"""

import time
from typing import Any, Dict, List, Optional

from parameter_store import store
from session_logger import SessionLogger
from settings import SESSIONS_DIR, SessionSettingsManager


# Parameter-store keys are filtered to this prefix before being sent
# to the session logger's OGB stream. SPS-mirror entries are
# always-on OGB consumers, so logging this prefix gives us full
# coverage of every input the router or the mirror could care about.
_OGB_PREFIX = "OGB/"

# Record raw contacts (debug): which packets, by VRChat's own name, the
# recording keeps -- every OGB / SPS / SPS 3 zone and app parameter
# (OGB/..., OGB_ENABLED), VRCFury Haptics' VFH/..., TPS, and avatar loads.
_RAW_PREFIXES = ("OGB", "VFH/", "TPS_Internal/", "avatar/change")


class SessionsFacade:
    """Mixin: VR session logger management. Composed into OscGoesPurrrApp."""

    # ------------------------------------------------------------------
    # Init / shutdown wiring (called from main.py)
    # ------------------------------------------------------------------

    def _session_init_components(self) -> None:
        """Build the logger + settings instances. Must run once before
        any session can start. Called from OscGoesPurrrApp.__init__."""
        self._session_settings: SessionSettingsManager = SessionSettingsManager()
        self._session_logger: SessionLogger = SessionLogger(SESSIONS_DIR)
        # Cached at start so the broadcast adapter doesn't reach into
        # the logger's internals every motor tick to compute t_ms.
        self._session_started_at_unix: Optional[float] = None

    def _session_auto_start_if_configured(self) -> None:
        """Honour `enabled and auto_start` from the settings file by
        starting a session on app launch. Called from main.py after
        all engines and the routing tick are wired up."""
        try:
            s = self._session_settings.snapshot()
        except Exception:
            return
        if not (s.get("enabled") and s.get("auto_start")):
            return
        try:
            self.start_session_logging()
        except Exception as e:
            self.log_message(f"Session logger auto-start failed: {e}")

    def _session_stop_for_shutdown(self) -> None:
        """Best-effort stop so the footer + final flush land before
        the process exits. Called from quit_app."""
        try:
            self.stop_session_logging()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Public API — start / stop
    # ------------------------------------------------------------------

    def start_session_logging(self) -> Optional[str]:
        """Open a new session file with current-app metadata in the
        header, wire the motor_router broadcast, and prune old files
        per the retention setting. Returns the session id, or None
        if a session is already running (idempotent guard)."""
        if self._session_logger.is_running:
            return self._session_logger.current_session and self._session_logger.current_session.get("id")
        # Symmetric interlock with replay (start_replay refuses while
        # recording): a recording started mid-replay would capture the
        # reconstructed replayed stream as a fresh "live" session.
        if getattr(self, "_replay_active", False) or \
                getattr(self, "_replay_loading", False):
            self.log_message("Can't record while replaying — stop replay "
                             "first.")
            return None
        # Retention pruning runs on every start (not on stop, not on a
        # timer) — see docs/SESSION_LOGGING.md. A size limit replaces the
        # file count: the logger keeps the folder under it, on its own
        # thread, as the recording starts and as each part begins.
        cap = self._session_settings.get_max_total_bytes()
        self._session_logger.set_size_limit(cap)
        self._session_logger.set_part_preamble(self._session_part_preamble)
        if not cap:
            try:
                keep = self._session_settings.get_retention()
                SessionLogger.prune(SESSIONS_DIR, keep_n=keep)
            except Exception:
                pass
        metadata = self._session_build_metadata()
        sid = self._session_logger.start(metadata)
        # Cache start time for the broadcast adapter's relative-ms math.
        cs = self._session_logger.current_session or {}
        self._session_started_at_unix = float(cs.get("started_at_unix", 0.0))
        # Hook the routers AFTER the file is open + state is cached, so
        # the very first broadcast already has a sane start time.
        try:
            if hasattr(self, "motor_router") and self.motor_router is not None:
                self.motor_router.set_session_broadcast(self._session_on_motor)
        except Exception as e:
            self.log_message(f"Session logger: failed to hook motor_router: {e}")
        self._session_raw_sync()
        self.log_message(f"Session logging started → {sid}")
        return sid

    def start_debug_recording(self) -> Optional[str]:
        """The OSC Inspector's Debug recording button: a session with every
        contact packet in it, starting now. Switches session logging and
        Record raw contacts on (remembered); a session already recording
        just gains the contacts from here on. Returns the session id, or
        None when it can't start (a replay is running)."""
        self._session_settings.set_enabled(True)
        self._session_settings.set_raw_contacts(True)
        if self.is_session_logging_active():
            self._session_raw_sync()
            return (self._session_logger.current_session or {}).get("id")
        return self.start_session_logging()

    def stop_session_logging(self) -> None:
        """Stop the current session (idempotent). Unhooks the
        motor_router broadcast so the per-tick callback drops back to
        a single None comparison."""
        try:
            if hasattr(self, "motor_router") and self.motor_router is not None:
                self.motor_router.set_session_broadcast(None)
        except Exception:
            pass
        store.clear_contact_tap()
        if not self._session_logger.is_running:
            self._session_raw_on = False
            return
        sid = (self._session_logger.current_session or {}).get("id", "?")
        # Raw stays "on" while the logger drains what's queued: a part
        # that starts in that drain still opens with the avatar's contacts.
        self._session_logger.stop()
        self._session_raw_on = False
        self._session_started_at_unix = None
        self.log_message(f"Session logging stopped → {sid}")

    def is_session_logging_active(self) -> bool:
        return bool(self._session_logger and self._session_logger.is_running)

    # ------------------------------------------------------------------
    # Public API — status + library
    # ------------------------------------------------------------------

    def get_session_logging_status(self) -> Dict[str, Any]:
        """One-shot status for the UI: settings snapshot + (if a session
        is active) live duration/event-count/size info."""
        settings = self._session_settings.snapshot()
        active = self._session_logger.current_session if self._session_logger else None
        return {
            "settings":      settings,
            "active":        active,
            "sessions_dir":  str(SESSIONS_DIR),
        }

    def list_logged_sessions(self) -> List[Dict[str, Any]]:
        return SessionLogger.list_sessions(SESSIONS_DIR)

    def delete_logged_session(self, session_id: str) -> bool:
        return SessionLogger.delete_session(SESSIONS_DIR, session_id)

    def delete_all_logged_sessions(self) -> int:
        return SessionLogger.delete_all_sessions(SESSIONS_DIR)

    def get_sessions_dir(self) -> str:
        return str(SESSIONS_DIR)

    def open_sessions_folder(self) -> bool:
        """Pop up the platform file browser at the sessions directory.
        Returns True on success. Defensive: never raises."""
        path = str(SESSIONS_DIR)
        try:
            from utilities import open_folder
            open_folder(path)
            return True
        except Exception as e:
            self.log_message(f"Session folder open failed ({path}): {e}")
            return False

    # ------------------------------------------------------------------
    # Public API — settings
    # ------------------------------------------------------------------

    def get_session_settings(self) -> Dict[str, Any]:
        return self._session_settings.snapshot()

    def set_session_settings(self, enabled: Optional[bool] = None,
                             auto_start: Optional[bool] = None,
                             retention: Optional[int] = None,
                             raw_contacts: Optional[bool] = None,
                             max_total_gb: Optional[int] = None) -> None:
        """Update one or more fields. Passing None for a field leaves
        it untouched. Cheap — the settings manager persists each
        write so the UI doesn't need a separate save call."""
        if enabled is not None:
            self._session_settings.set_enabled(bool(enabled))
        if auto_start is not None:
            self._session_settings.set_auto_start(bool(auto_start))
        if retention is not None:
            self._session_settings.set_retention(int(retention))
        if raw_contacts is not None:
            self._session_settings.set_raw_contacts(bool(raw_contacts))
            self._session_raw_sync()   # takes effect in a running session
        if max_total_gb is not None:
            self._session_settings.set_max_total_gb(int(max_total_gb))
            # A running recording keeps its part size; the new limit
            # decides what's kept from its next part on.
            self._session_logger.set_size_limit(
                self._session_settings.get_max_total_bytes())

    # ------------------------------------------------------------------
    # Raw contact recording (debug)
    # ------------------------------------------------------------------

    _session_raw_on = False

    def _session_raw_sync(self) -> None:
        """Hand live contact packets to the logger while a session records
        with Record raw contacts on, and stop otherwise. Starting mid-avatar
        first writes what the store already has, so a replay knows the
        avatar's constants (DepthRadius, LengthMult2 ...) that never come
        as packets."""
        want = (self.is_session_logging_active()
                and self._session_settings.get_raw_contacts())
        if not want:
            store.clear_contact_tap()
            self._session_raw_on = False
            return
        if self._session_raw_on:
            return
        try:
            values, types = store.contact_snapshot(_RAW_PREFIXES)
            self._session_logger.log_raw_snapshot(
                self._session_t_ms(), values, types, "store")
        except Exception:
            pass
        store.set_contact_tap(self._session_on_raw_packet,
                              self._session_on_raw_snapshot, _RAW_PREFIXES)
        self._session_raw_on = True

    def _session_t_ms(self) -> float:
        started = self._session_started_at_unix
        return (time.time() - started) * 1000.0 if started else 0.0

    def _session_on_raw_packet(self, address: str, value: Any) -> None:
        """Store tap, on the OSC thread: queue only."""
        self._session_logger.log_raw(self._session_t_ms(), address, value)

    def _session_part_preamble(self):
        """Logger's writer thread, as a new part of a recording starts: the
        avatar's contacts so far, so the part replays on its own -- None
        while raw contacts aren't recorded."""
        if not self._session_raw_on:
            return None
        return store.contact_snapshot(_RAW_PREFIXES)

    def _session_on_raw_snapshot(self, values: Dict[str, Any],
                                 types: Dict[str, str]) -> None:
        """Store tap after an avatar load (OSCQuery): queue only."""
        self._session_logger.log_raw_snapshot(
            self._session_t_ms(), values, types, "oscquery")

    # ------------------------------------------------------------------
    # Routing-thread adapters (private)
    # ------------------------------------------------------------------

    def _session_on_motor(self, device_name: str, motor_idx: int,
                          intermediates: Dict[str, Any]) -> None:
        """Adapter for motor_router.set_session_broadcast. Translates
        wall-clock `t_unix` into relative ms and forwards to
        logger.log_motor. Runs on the routing thread (UI thread)."""
        if not self.is_session_logging_active():
            return
        # Stamped here, on the session's own clock: the broadcast runs
        # inside the routing tick, and its "t_unix" is the router's clock
        # -- time.monotonic, not wall time -- which once put every motor
        # line about -1.8e12 ms before its session started.
        t_ms = self._session_t_ms()
        try:
            self._session_logger.log_motor(
                t_ms, device_name, motor_idx,
                intermediates.get("d_raw",    0.0),
                intermediates.get("s_raw",    0.0),
                intermediates.get("d_shaped", 0.0),
                intermediates.get("s_shaped", 0.0),
                intermediates.get("mixed",    0.0),
                intermediates.get("out",      0.0),
                intermediates.get("contact",  0.0),
            )
        except Exception:
            # Hot-path safety: never let a logger glitch break routing.
            pass

    def _session_sample_tick(self) -> None:
        """Called from routing_tick once per tick while a session is
        recording. Pulls the current OGB-param snapshot and pushes it
        through the logger.

        Motor events are pushed by the broadcast callback in
        `_session_on_motor`; this method handles the stream that
        isn't naturally per-motor."""
        if not self.is_session_logging_active():
            return
        if self._session_started_at_unix is None:
            return
        import time as _time
        t_ms = (_time.time() - self._session_started_at_unix) * 1000.0

        # ---- OGB stream ----
        try:
            params = store.get_all_parameters() or {}
        except Exception:
            params = {}
        if params:
            ogb_only = {
                k: v for k, v in params.items() if k.startswith(_OGB_PREFIX)
            }
            if ogb_only:
                try:
                    self._session_logger.log_ogb(t_ms, ogb_only)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Private metadata builder
    # ------------------------------------------------------------------

    def _session_build_metadata(self) -> Dict[str, Any]:
        """Assemble the header dict from whatever facades exist on the
        controller. Every field is defensive — missing data turns into
        a null or an empty list rather than a crash."""
        meta: Dict[str, Any] = {}

        # Active mode (the "profile" key name is kept so existing session
        # files and their readers stay parseable).
        try:
            info = self.mode_manager.get_active_profile_info()
            meta["profile"] = info.get("name", "") or ""
        except Exception:
            meta["profile"] = ""

        # Avatar id (no name available without OSCQuery lookup; leave null)
        try:
            meta["avatar_id"] = self.mode_manager.current_avatar_id or None
        except Exception:
            meta["avatar_id"] = None

        # Router rate from app settings
        try:
            hz = int(self.get_app_setting("router_poll_rate_hz", 90))
        except Exception:
            hz = 90
        meta["router_hz"] = max(10, min(240, hz))

        # Which build recorded it, and whether raw contacts are in it.
        try:
            from version import __version__
            meta["app_version"] = str(__version__)
        except Exception:
            meta["app_version"] = None
        try:
            meta["raw_contacts"] = bool(
                self._session_settings.get_raw_contacts())
        except Exception:
            meta["raw_contacts"] = False

        # Connected toys (name + motor_count)
        toys: List[Dict[str, Any]] = []
        try:
            if self.haptic_engine and self.haptic_engine.is_connected:
                counts = self.haptic_engine.get_motor_count_map() or {}
                for name in self.haptic_engine.list_connected_device_names() or []:
                    toys.append({
                        "name":        name,
                        "motor_count": int(counts.get(name, 0)),
                    })
        except Exception:
            pass
        meta["toys"] = toys

        return meta
