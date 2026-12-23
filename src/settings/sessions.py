"""Session-logger preferences: master enable, auto-start, retention."""

import json
import os
from typing import Any, Dict

import settings_history
from utilities import atomic_write_json

from ._paths import SESSIONS_SETTINGS_FILE


class SessionSettingsManager:
    """Persists the session logger's user-facing preferences.

    The values here are read by the controller's session facade — the
    logger engine itself stays primitive in / primitive out and
    doesn't import settings."""

    DEFAULTS: Dict[str, Any] = {
        # Master toggle. Opt-in: a fresh install does not record by
        # default — the user explicitly turns it on from the Sessions
        # tab (matches the SPS-mirror precedent).
        "enabled":    False,
        # When True (and `enabled` is also True), a new session starts
        # automatically on app launch. False means the user clicks
        # Start each time they want to record.
        "auto_start": False,
        # Maximum number of session files kept on disk. On each new
        # session start, anything beyond this count is pruned
        # oldest-first. Default 20 holds roughly a week of "1 session
        # per day" use before rotation.
        "retention":  20,
        # Debug: also record every contact packet as it arrives (VRChat's
        # own names, arrival times) and the avatar's contact parameters
        # at each load, so a replay runs the exact same input through
        # OGP. Bigger files; off unless someone is chasing a bug.
        "raw_contacts": False,
        # Keep at most this many GB of sessions in all; 0 = no limit (the
        # file count above decides). With a limit, a recording is written
        # in parts of a tenth of it and the oldest files go first -- for a
        # long debug recording that must not fill the disk.
        "max_total_gb": 0,
    }

    _RETENTION_MIN = 1
    _RETENTION_MAX = 1000
    MAX_TOTAL_GB_MAX = 1000
    HISTORY_KEY = "sessions"
    HISTORY_LABEL = "Sessions"

    def __init__(self):
        self.settings: Dict[str, Any] = {}
        self._load_or_create_defaults()
        settings_history.track(self)       # Ctrl+Z (settings_history.py)

    def _load_or_create_defaults(self) -> None:
        if os.path.exists(SESSIONS_SETTINGS_FILE):
            try:
                with open(SESSIONS_SETTINGS_FILE, "r") as f:
                    loaded = json.load(f)
                    if isinstance(loaded, dict):
                        self.settings = {**self.DEFAULTS, **loaded}
                        return
            except (json.JSONDecodeError, IOError) as e:
                print(f"Session settings load error: {e}, using defaults")
        self.settings = dict(self.DEFAULTS)
        self._save()

    def _save(self) -> None:
        try:
            atomic_write_json(SESSIONS_SETTINGS_FILE, self.settings, indent=2)
        except OSError as e:
            print(f"Session settings save error: {e}")
        settings_history.saved(self)

    # ---- enabled (master) ----

    def get_enabled(self) -> bool:
        return bool(self.settings.get("enabled", False))

    def set_enabled(self, value: bool) -> None:
        self.settings["enabled"] = bool(value)
        self._save()

    # ---- auto-start on app launch ----

    def get_auto_start(self) -> bool:
        return bool(self.settings.get("auto_start", False))

    def set_auto_start(self, value: bool) -> None:
        self.settings["auto_start"] = bool(value)
        self._save()

    # ---- retention ----

    def get_retention(self) -> int:
        try:
            v = int(self.settings.get("retention", 20))
        except (TypeError, ValueError):
            return 20
        return max(self._RETENTION_MIN, min(self._RETENTION_MAX, v))

    def set_retention(self, value: int) -> None:
        try:
            v = max(self._RETENTION_MIN, min(self._RETENTION_MAX, int(value)))
        except (TypeError, ValueError):
            v = 20
        self.settings["retention"] = v
        self._save()

    # ---- raw contact recording (debug) ----

    def get_raw_contacts(self) -> bool:
        return bool(self.settings.get("raw_contacts", False))

    def set_raw_contacts(self, value: bool) -> None:
        self.settings["raw_contacts"] = bool(value)
        self._save()

    # ---- size limit ----

    def get_max_total_gb(self) -> int:
        try:
            v = int(self.settings.get("max_total_gb", 0) or 0)
        except (TypeError, ValueError):
            return 0
        return max(0, min(self.MAX_TOTAL_GB_MAX, v))

    def set_max_total_gb(self, value: int) -> None:
        try:
            v = max(0, min(self.MAX_TOTAL_GB_MAX, int(value)))
        except (TypeError, ValueError):
            v = 0
        self.settings["max_total_gb"] = v
        self._save()

    def get_max_total_bytes(self) -> int:
        """The limit in bytes (GB as Windows shows them, 1024^3); 0 = none."""
        return self.get_max_total_gb() * 1024 ** 3

    # ---- snapshot for UI ----

    def snapshot(self) -> Dict[str, Any]:
        """Read-only view of every field. Used by the UI panel to
        populate its toggles + spin boxes in one round-trip."""
        return {
            "enabled":      self.get_enabled(),
            "auto_start":   self.get_auto_start(),
            "retention":    self.get_retention(),
            "raw_contacts": self.get_raw_contacts(),
            "max_total_gb": self.get_max_total_gb(),
        }
