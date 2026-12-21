"""Filesystem paths for all per-user settings files.

Kept in one module so the individual settings managers and the
ModeManager all agree on AppData layout. Importing this module
ensures the AppData directory exists.
"""

import os
import sys
from pathlib import Path

from constants import APP_NAME


def _config_root(platform: str = sys.platform) -> Path:
    """The per-user settings root: AppData\\Roaming on Windows, where every
    release so far has kept its files, and the XDG config folder
    (~/.config unless $XDG_CONFIG_HOME says otherwise) elsewhere."""
    if platform == "win32":
        return Path.home() / "AppData" / "Roaming"
    xdg = os.environ.get("XDG_CONFIG_HOME", "")
    # The XDG spec: a relative path is invalid and must be ignored.
    if xdg and os.path.isabs(xdg):
        return Path(xdg)
    return Path.home() / ".config"


# AppData directory for persistent storage (the name stayed from the
# Windows-only days; on Linux it is ~/.config/OscGoesPurrr). Help texts
# write it as constants.SETTINGS_DIR_DISPLAY.
APPDATA_DIR = _config_root() / APP_NAME

# Routing modes + rig + feel (schema v4, managed by ModeManager in
# config_manager.py). This is the live config file, and the only one the
# app reads or writes.
#
# There is deliberately NO migration from any earlier config. While the app
# is pre-release, a schema bump starts from defaults rather than carrying a
# reader for every shape the file has ever had. The distinct filename still
# earns its keep: an older build finds no modes.json and starts fresh
# instead of renaming a file it cannot parse.
MODES_FILE = APPDATA_DIR / "modes.json"

# App settings file path
APP_SETTINGS_FILE = APPDATA_DIR / "app_settings.json"

# Known devices file path — global registry of every toy that's ever been
# connected, independent of any profile. Lets new/empty profiles still show
# previously-seen toys with default settings.
KNOWN_DEVICES_FILE = APPDATA_DIR / "known_devices.json"

# Synthetic SPS sources file path — global registry of user-defined virtual
# contact zones (proximity + activation gate + velocity multiplier). Global,
# like known_devices, so the sources are shared across profiles and visible
# to the Buttplug router. See sps_source.py.
SPS_SOURCES_FILE = APPDATA_DIR / "sps_sources.json"

# Session logger: a directory holding one JSONL file per recorded VR
# session, plus a tiny settings file for the engine's enable / auto-start
# / retention preferences. The directory is created at first session
# start, not on import, because it's empty until the user opts in.
SESSIONS_DIR = APPDATA_DIR / "sessions"
SESSIONS_SETTINGS_FILE = APPDATA_DIR / "sessions_settings.json"

# Shockers (PiShock / OpenShock hub) — USB port, safety limits, the
# OpenShock shocker list and the page's rules (continuous / contact
# triggers / impact tiers). Global like sps_sources: the rules name
# avatar parameters, not a mode's routing.
PISHOCK_SETTINGS_FILE = APPDATA_DIR / "pishock_settings.json"

# Suits — the bHaptics suit (direct Bluetooth) and the OWO suit (through
# the My OWO app): per-position / per-muscle settings, the OWO ceilings and
# the zone routes both share. Global like the shocker rules. Its own name:
# the full edition keeps separate bHaptics / OWO files in this same folder.
SUITS_SETTINGS_FILE = APPDATA_DIR / "suits_settings.json"

# PSVR2 headset rumble (through the user's own PSVR2Toolkit) — the rumble
# band, the command cap and what drives it. The full edition's file name
# and shape, which shares this folder: both read the same band.
PSVR2_SETTINGS_FILE = APPDATA_DIR / "psvr2_settings.json"

# DG-Lab Coyote 3.0 e-stim, up to two of them over Bluetooth — each slot's
# device, its limits and what drives each channel. The full edition's file
# name, which shares this folder: its own keys are left as they are, this
# edition's live under "slots".
COYOTE_SETTINGS_FILE = APPDATA_DIR / "coyote_settings.json"

# Friends — your nickname, your contact list and what each friend may do.
# The link's identity is a key pair in its own binary file, NOT a .json:
# settings backups copy every top-level *.json, and a backup restored on a
# second PC must not make it the same friend as the first.
FRIENDS_SETTINGS_FILE = APPDATA_DIR / "friends.json"
FRIENDS_KEY_FILE = APPDATA_DIR / "friends_key.bin"

# Parameter boards — the Avatar Remote page's avatars, presets, categories
# and controls (VRC Parameter Relay's boards, in OGP). One file so the
# settings backups carry them.
PARAM_BOARDS_FILE = APPDATA_DIR / "param_boards.json"

# Usage statistics — lifetime totals (on-time, thrusts, per-toy /
# per-zone usage) plus the recent-session summaries. Owned by
# stats_tracker.StatsTracker, not a settings manager.
STATS_FILE = APPDATA_DIR / "stats.json"

# Usage history behind the Statistics charts — one timeline per session
# plus active time per clock hour. Owned by stats_history.StatsHistory.
# Separate from stats.json on purpose: the full edition shares this folder
# and rewrites stats.json with only the keys it knows.
STATS_SESSIONS_DIR = APPDATA_DIR / "stats_sessions"
STATS_HOURS_FILE = APPDATA_DIR / "stats_hours.json"

# Who each session was with — session tags and per-person totals. Owned by
# stats_people.StatsPeople; apart from stats.json for the same reason.
STATS_PEOPLE_FILE = APPDATA_DIR / "stats_people.json"

# What Statistics counts from the log (shocks, vibrates and beeps by shocker
# and source, friends' drive time and Avatar Remote sets) plus the suits' and
# trackers' on-time, lifetime and per session. Owned by
# stats_events.StatsEvents; apart from stats.json for the same reason.
STATS_EVENTS_FILE = APPDATA_DIR / "stats_events.json"

# The log (who did what: friends, Me, web remote guests, your avatar's
# behaviours) — one JSON Lines file per day, the last 30 days. Owned by
# event_log.EventLog. In a folder of its own and never a .json: settings
# backups copy every top-level *.json, and it's no setting.
EVENT_LOG_DIR = APPDATA_DIR / "event_log"


os.makedirs(APPDATA_DIR, exist_ok=True)
