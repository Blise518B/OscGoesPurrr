# OscGoesPurrr - Main Orchestrator (The Traffic Cop)
#
# This file is the Controller. It boots the threads, holds the
# mode_manager, drains the cross-thread queue, and routes data
# between layers. Per-engine UI-facing methods live as mixins under
# `controllers/` and are composed into OscGoesPurrrApp via multiple
# inheritance below.
#
# See ARCHITECTURE.md for the full picture (Brain / Eardrum / Muscles
# family / stateless Routers / Face / Traffic Cop) and the four
# anti-tangling rules that keep the layers separate.

import threading
import asyncio
import queue
import sys
import time
from typing import Any, Dict, List, Optional

# ModeManager from config manager module
import antistuck
from config_manager import ModeManager

# UI Components for the Visual Shell (The Face / View)
from ui_components import OscGoesPurrrUI

# Haptic Engine for async hardware operations
from haptic_engine import HapticEngine

# VRChat OSC Manager for OSC discovery and routing
from vrchat_osc import VRChatOSCManager
from osc_router_518 import ROUTER_HOST, ROUTER_PORT, Router518Fallback
from motor_router import MotorRouter
from parameter_store import store
from precise_alarm import PreciseAlarm
import sps3_zone
from motor_param_out import resolve_param_out
from queue_drain import drain_and_coalesce
from constants import *
from utilities import (
    classify_ogb_zone, value_to_hex_color, toggle_windows_console,
    create_default_icon, relaunch_self, open_folder, png_bytes,
    set_windows_app_id,
)
from version import __version__, build_number
import debug_log
import link_handoff
import update_checker
import updater
from settings import APPDATA_DIR
from settings_snapshots import list_snapshots, make_snapshot, restore_snapshot

# Per-engine facade mixins extend the controller's call surface without
# bloating main.py — each mixin's docstring covers its assumed attributes.
from controllers import (
    IntifaceFacade,
    OscFacade,
    ModesFacade,
    SessionsFacade,
    SpsSourcesFacade,
    StatsFacade,
    PeopleFacade,
    ThrustParamsFacade,
    ReplayFacade,
    SteamVRToysFacade,
    PiShockFacade,
    SuitsFacade,
    PSVR2Facade,
    CoyoteFacade,
    FriendsFacade,
    ParamsFacade,
    ToySoundsFacade,
    PresenceFacade,
    WhatsNewFacade,
    InterestsFacade,
    TourFacade,
    AwayFacade,
    LogFacade,
    HistoryFacade,
)


class OscGoesPurrrApp(
    IntifaceFacade,
    OscFacade,
    ModesFacade,
    SessionsFacade,
    SpsSourcesFacade,
    StatsFacade,
    PeopleFacade,
    ThrustParamsFacade,
    ReplayFacade,
    SteamVRToysFacade,
    PiShockFacade,
    SuitsFacade,
    PSVR2Facade,
    CoyoteFacade,
    FriendsFacade,
    ParamsFacade,
    ToySoundsFacade,
    PresenceFacade,
    WhatsNewFacade,
    InterestsFacade,
    TourFacade,
    AwayFacade,
    LogFacade,
    HistoryFacade,
):
    def __init__(self):
        self.async_loop: asyncio.AbstractEventLoop = None

        # Ctrl+Z / Ctrl+Y (settings_history.py): the one history, made
        # before any settings store loads -- each tracks itself as it does.
        self._history_init()
        
        # Thread-safe communication queue (standard library, not asyncio)
        self.thread_queue: queue.Queue = queue.Queue()

        # One-shot settings snapshot — BEFORE ModeManager loads, so a
        # schema migration can never eat the only copy of the
        # pre-migration files. Runs exactly once per launch; there is
        # deliberately no background backup process.
        snap_dir = make_snapshot(APPDATA_DIR)
        if snap_dir:
            print(f"[snapshots] settings backed up to {snap_dir}")

        # Mode manager instance (modes + wiring + all settings managers)
        self.mode_manager = ModeManager()

        # Seed the shared wiring store AND every mode's feel layer with
        # every known toy on startup, so a stale config from before the
        # global registry existed gets unified the first time you launch
        # the new build.
        self._seed_known_devices()
        print(f"[modes] known toys: {list(self.mode_manager.known_devices.all().keys())}")

        # UI Component - handles all GUI rendering and updates
        self.ui: OscGoesPurrrUI = None
        
        # Haptic Engine - async hardware interface (single source of truth for connection state)
        self.haptic_engine: Optional[HapticEngine] = None
        
        # Signal raised by the async worker thread once its event loop is
        # bound; replaces the old polling-sleep startup race.
        self._loop_ready = threading.Event()

        # Auto-refresh state - loaded from config in _setup_components
        self.auto_refresh_enabled = True
        self._auto_refresh_task = None  # For storing the periodic scan task
        
        # Auto-connect state - loaded from config in _setup_components
        self.auto_connect_enabled = True
        self._auto_connect_task = None  # For storing the auto-connect retry loop task reference
        
        # OSC Debugger state
        self.is_debugging_osc = False
        
        # UI Lock - prevent programmatic UI changes from echoing back to the controller
        self._is_updating_ui = False
        
        # Dirty flag to debounce rapid OSC bundles
        self._needs_recalculation = False
        # The routing tick sleeps (ROUTER_IDLE_MS) while nothing moves and
        # wakes at once when something does (_wake_routing). A wake starts
        # a new chain of ticks; `_routing_gen` retires the sleeping one.
        self._routing_asleep = False
        self._routing_gen = 0
        # The tick's beat comes from a PreciseAlarm (made in run()): a QTimer
        # here fell back to Windows' 15.6 ms step once OGP ran more than 16
        # timers, so "90 Hz" ticked at 64 Hz. `_routing_alarm_gen` is the
        # generation the alarm was armed for; a ring of an older one is void.
        self._routing_alarm: Optional[PreciseAlarm] = None
        self._routing_alarm_gen = -1
        self._routing_due: Optional[float] = None    # perf_counter time of the next beat

        # Update state. `_pending_update` is the last check's result,
        # kept so the Install button doesn't re-query GitHub; the thread
        # handle guards against two concurrent downloads.
        self._pending_update: Optional[Dict[str, Any]] = None
        self._update_download_thread: Optional[threading.Thread] = None

        # Per-toy soft-mute set. Session-only, never persisted: cleared on
        # app start (trivially, by being an empty set here) and on every
        # app start. Mode switches deliberately KEEP mutes (see
        # ModesFacade.switch_mode — a safety toggle must not lift because
        # the user tapped Low → Medium from the VR menu). Mute forces
        # the engine target to 0 while the mixer keeps computing real
        # values so the meter still shows what would be playing.
        self._muted_devices: set = set()

        # Initialize components in correct order
        self._setup_components()
        
        # Apply OS-level settings on boot
        self.apply_console_visibility()
    
    def _setup_components(self):
        """Initialize UI component and backend services."""
        # Instantiate Haptic Engine (now owns its own state)
        self.haptic_engine = HapticEngine(self.thread_queue)

        # Tell the engine how to provision the Buttplug server: spawn our own
        # bundled intiface-engine ("integrated", the default) or connect to a
        # user-run Intiface Central ("external"). Read from the persisted
        # setting; the live toggle goes through set_intiface_integrated().
        self.haptic_engine.set_connection_mode(
            "integrated"
            if self.mode_manager.app_settings.get("use_integrated_intiface", True)
            else "external"
        )
        # And where that external Intiface runs ("" = find it by itself).
        self.haptic_engine.set_intiface_address(
            str(self.mode_manager.app_settings.get("intiface_address", "") or ""))

        # Initialize standalone OSC routing engine
        self.motor_router = MotorRouter(get_sleep_active=self.is_sleep_active,
                                        get_master_scale=self.get_master_scale,
                                        get_friend_drive=self.get_friend_drive_mode,
                                        get_toy_sleep=self.is_toy_sleep_on)

        # Tune view's pattern player + source picker were deleted in
        # Cut 8 of the chain-inlined-tuning redesign; the parametric
        # simulator now lives on MotorChainListWidget itself and uses
        # the router's per-(motor, chain) value-provider API and
        # toy-output suppression set (see docs/CHAIN_INLINED_TUNING.md
        # § "Phased delivery"). The router exposes these via
        # `set_chain_value_provider` / `should_send_to_toy`.

        # VR session logger — built dead by default. The actual file
        # only opens once start_session_logging() is called (manually
        # from the UI, or automatically via _session_auto_start_if_configured
        # when the user has enabled both `enabled` and `auto_start`).
        # See docs/SESSION_LOGGING.md for the architecture and on-disk format.
        self._session_init_components()

        # Instantiate VRChat OSC Manager
        bind_all = self.mode_manager.app_settings.settings.get("bind_all_interfaces", True)
        self.osc_manager = VRChatOSCManager(local_listen_port=0, bind_all_interfaces=bind_all)

        # 518 router fallback (518Hub docs/STANDARD.md): watches for VRChat's
        # direct stream going quiet and, only then, subscribes our receive
        # port at the local router so data keeps arriving when VRChat's mDNS
        # listener has died mid-session. The state getter re-reads the manager
        # every tick — toggle_osc_connection replaces the whole manager object
        # on reconnect, and the port only exists after the deferred bind, so
        # nothing here may be captured once.
        # Tier changes are logged through the thread queue, never straight to
        # self.log_message: the ladder runs on its own thread and log_message
        # touches Qt widgets.
        self.router518 = Router518Fallback(
            self._osc_flow_state,
            log=lambda m: self.thread_queue.put(("ui_update", m)))

        # Link our router to the global OSC callback
        self.osc_manager.global_osc_callback = self.on_osc_message

        # Connection hook - push to queue for thread-safe UI update
        self.osc_manager.on_connected = lambda ports: self.thread_queue.put(
            ("osc_status", (True, ports.get("local_listen_port")))
        )
        # Disconnect hook (mDNS removal or health-check failure) -- routes the
        # same queue message so the UI/log path is symmetric.
        self.osc_manager.on_disconnected = lambda: self.thread_queue.put(
            ("osc_status", (False, self.osc_manager.local_listen_port if self.osc_manager else None))
        )
        
        # Load profiles using profile manager (also initializes app_settings)
        self.mode_manager.load_profiles()
        
        # Load app settings (auto_connect, auto_refresh)
        self.auto_refresh_enabled = self.mode_manager.app_settings.get("auto_refresh", True)
        self.auto_connect_enabled = self.mode_manager.app_settings.get("auto_connect", True)
        
        # Toys in SteamVR — before the UI, whose Settings page reads its
        # status while it is built. A no-op unless the user switched it on.
        try:
            self._steamvr_toys_init()
        except Exception as e:
            print(f"[steamvr-toys] init failed: {e}")

        # The log of who did what (friends, Me, web remote guests, your
        # avatar's behaviours) — before the shockers, whose rules report to
        # it, and Friends, which writes most of it. Its own thread reads the
        # last 30 days and writes the day files; nothing waits for the disk.
        try:
            self._event_log_init()
        except Exception as e:
            print(f"[log] init failed: {e}")

        # Shockers (a PiShock or OpenShock hub on USB) — behind its feature
        # switch, off by default. Built before the UI, whose Shockers page
        # reads its status and rules while it is built; nothing connects
        # unless the feature is on AND the user asked for it (Connect, or
        # connect-on-start).
        try:
            self._pishock_init()
        except Exception as e:
            print(f"[pishock] init failed: {e}")

        # Suits (a bHaptics suit over Bluetooth, an OWO suit through the My
        # OWO app) — each behind its own feature switch, off by default.
        # Before the UI, whose Suits page reads their status while it is
        # built.
        try:
            self._suits_init()
        except Exception as e:
            print(f"[suits] init failed: {e}")

        # PSVR2 headset rumble (through the user's own PSVR2Toolkit) --
        # behind its feature switch, off by default, Windows only. The
        # toolkit's DLL loads only once the feature is on.
        try:
            self._psvr2_init()
        except Exception as e:
            print(f"[psvr2] init failed: {e}")

        # DG-Lab Coyote 3.0 e-stim, up to two over Bluetooth -- behind its
        # feature switch, off by default. Nothing touches the radio until
        # the feature is on, no Coyote is joined before Connect, and only
        # one the user picked for a slot ever is.
        try:
            self._coyote_init()
        except Exception as e:
            print(f"[coyote] init failed: {e}")

        # Avatar Remote (avatar boards, VRC Parameter Relay's board inside OGP)
        # — behind its feature switch, off by default. Before Friends, whose
        # link shares the worn avatar's board, and before the UI.
        try:
            self._params_init()
        except Exception as e:
            print(f"[params] init failed: {e}")

        # Friends (other OGP users over the internet) — on by default, but
        # the link only goes online once a nickname is set. Before the UI,
        # whose Friends page reads its status while it is built.
        try:
            self._friends_init()
        except Exception as e:
            print(f"[friends] init failed: {e}")

        # Usage statistics — lifetime totals + per-session summaries. Needs
        # the motor router (thrust counter), and comes before the UI, whose
        # Statistics page and Sessions tab ask for the session list while
        # they are built (they used to ask before this existed -- a
        # friend's report, 2026-11-03). Sampling rides the 1 Hz
        # refresh_device_states heartbeat in run(), and _stats_shutdown()
        # in quit_app closes the session.
        self._stats_init()

        # Off while you're away (AFK, GoGo Loco's AFK, picked parameters):
        # the sources it watches, before the UI, whose Safety card and
        # status bar read them while they are built.
        self._away_init()

        # Every settings store exists now: each gets the hook that puts an
        # undo into effect (controllers/history_facade.py).
        self._history_hooks()

        # Instantiate UI Component (must be after haptic_engine is created).
        # The UI owns its own root window so this controller stays
        # framework-agnostic.
        self.ui = OscGoesPurrrUI(self)
        self._flush_log_before_ui()

        # Push window-chrome settings through the UI facade.
        self.ui.set_title(f"{APP_NAME} v{__version__} · b{build_number()}")
        # Where the window was, maximized if it was (window_state); the
        # plain geometry string is the fallback from older versions.
        saved = self.mode_manager.app_settings.settings
        if not self.ui.set_window_state(saved.get("window_state", "")):
            self.ui.set_geometry(saved.get("window_geometry", WINDOW_GEOMETRY))

        # Build stored devices UI after loading profiles
        self.ui.build_stored_devices_ui()
        if hasattr(self, "friends_link"):
            self._friends_ui_ready()
        if hasattr(self, "_params_book"):
            self._params_ui_ready()

        # Who each session was with: the opt-in VRChat-log tagging starts
        # here when it is switched on (statistics are up since before the UI).
        self._people_init()

    # Cap how many queue messages we drain per tick. Under an OSC storm this
    # keeps the UI thread responsive — anything not drained this tick gets
    # picked up on the next 100 ms poll.
    _QUEUE_BATCH_CAP = 500

    def process_async_queue(self):
        """Process messages from queue (called from main thread).

        Drains up to `_QUEUE_BATCH_CAP` messages per tick. Consecutive
        `osc_haptic_update` messages for the same `(device, motor)` are
        coalesced — only the most recent target value matters for hardware,
        so we drop the stale ones and dispatch a single command per motor.
        """
        # Collect-and-coalesce phase (pure, unit-tested in queue_drain.py):
        # haptic updates land latest-wins in a side dict keyed by
        # (device, motor) and replay at the end; the relative order of every
        # other event is preserved. Sequence preservation matters for stuff
        # like `connection_status` → `devices_found`.
        ordered_events, haptic_latest = drain_and_coalesce(
            self.thread_queue, self._QUEUE_BATCH_CAP)

        for msg in ordered_events:
            if not isinstance(msg, tuple):
                continue
            msg_type, data = msg

            if msg_type == "ui_update":
                try:
                    debug_log.get_logger("engine").info("%s", data)
                except Exception:
                    pass
                self.ui.log_message(data)
            elif msg_type == "connection_status":
                connected, server = data
                # Route through the controller method (NOT directly to UI) --
                # the controller method is what restarts the auto-reconnect
                # loop when `connected` is False. Calling self.ui directly
                # only repainted the status label and left the engine state
                # in limbo with no retries.
                self.update_connection_status(connected, server)
            elif msg_type == "devices_found":
                # Update the global known-toys registry so future
                # sessions still see these toys.
                _any_new = False
                for _info in (data.values() if isinstance(data, dict) else []):
                    if isinstance(_info, dict):
                        if self.mode_manager.known_devices.register(
                            _info.get("name", ""),
                            int(_info.get("motor_count", 1)),
                            _info.get("motor_kinds"),
                        ):
                            _any_new = True
                if _any_new:
                    # A never-before-seen toy: seed its wiring AND every
                    # mode's feel presets NOW, not at next boot — otherwise
                    # it plays with flat defaults in whatever mode is
                    # active (Sleep's wake gate wouldn't exist for it) and
                    # its feel silently changes after a restart.
                    self._seed_known_devices()
                self.ui.build_device_list_ui(data)
                changed_devices = self._sync_linear_configs(data)
                if changed_devices and hasattr(self.ui, "remove_device_frame"):
                    # Motor card structure depends on motor_kind (linear
                    # vs continuous-output choose different Output stage
                    # editors). When the engine reports a different
                    # kind for a toy that already has a UI frame, the
                    # cached frame is stale — rebuild ONLY the affected
                    # devices so the user sees the right labels and
                    # stage editor without disturbing other toys'
                    # expanded state, simulator panels, etc.
                    for dn in changed_devices:
                        try:
                            self.ui.remove_device_frame(dn)
                        except Exception:
                            pass
                    # build_device_list_ui re-adds devices that aren't
                    # in `device_ui_frames` — exactly the ones we just
                    # removed. Other toys are untouched.
                    self.ui.build_device_list_ui(data)
                # Re-evaluate the green-check vs yellow-warning icons
                # on every stored device frame so reconnects flip
                # back to connected immediately.
                self.ui.update_stored_devices_ui()
                self._steamvr_toys_event(self.steamvr_toys_on_devices_changed)
                self.toy_sounds_on_devices_changed()
                self.presence_on_devices_changed()
            elif msg_type == "battery_update":
                self.ui.update_battery_label(data["device_name"], data["level"])
                # friends see it on their card for that toy
                self._toy_batteries = {**getattr(self, "_toy_batteries", {}),
                                       data["device_name"]: data["level"]}
                self._steamvr_toys_event(self.steamvr_toys_on_battery,
                                         data["device_name"], data["level"])
            elif msg_type == "device_removed":
                device_name = data
                self.log_message(f"Toy disconnected: {device_name}")
                # A toy that dropped is the toy most likely to come back:
                # search hard for a while (only takes effect while no toy
                # is left connected -- see _toy_scan_pause).
                self.note_toy_search_wanted()
                # Frame stays (the device is "stored"); it just turns to
                # its grey offline outline.
                self.ui.update_stored_devices_ui()
                self._steamvr_toys_event(self.steamvr_toys_on_devices_changed)
                self.toy_sounds_on_devices_changed()
                self.presence_on_devices_changed()
            elif msg_type == "stored_devices_refresh":
                self.ui.build_stored_devices_ui()
            elif msg_type == "friends":
                kind, payload = data
                self._friends_on_queue(kind, payload)
            elif msg_type == "pishock_state":
                # the hub, its shocker list, a shocker's On or one of the
                # switches changed: the page and Home's row redraw
                self._pishock_state_changed()
                self.presence_on_devices_changed()
            elif msg_type == "shockosc_config":
                # the avatar's ShockOSC setting (its menu, a friend's set):
                # the Shockers' behaviours follow (shockosc_sync)
                self._shockosc_config_heard(*data)
            elif msg_type == "shockosc_rules":
                # ShockOSC behaviours' values changed by the sync: the page
                self._shockosc_rules_changed()
            elif msg_type == "psvr2_state":
                refresh = getattr(self.ui, "refresh_psvr2_status", None)
                if refresh is not None:
                    refresh()
                self.presence_on_devices_changed()
            elif msg_type == "coyote_state":
                refresh = getattr(self.ui, "refresh_coyote_status", None)
                if refresh is not None:
                    refresh()
                self.presence_on_devices_changed()
            elif msg_type == "suits_state":
                self._suits_note_connected()
                refresh = getattr(self.ui, "refresh_suits_status", None)
                if refresh is not None:
                    refresh()
                self.presence_on_devices_changed()
            elif msg_type == "osc_status":
                is_connected, port = data
                self.ui.update_osc_status(is_connected, port)
                # Force the liveness poller to re-apply on its next tick:
                # this event painted handshake-truth (yellow "NO DATA" /
                # red), and the poller owns the upgrade to green.
                self._last_osc_link_state = None
                if is_connected:
                    self.ui.log_message(f"VRChat OSC Connected! Listening on port {port}")
                    # Dump full diagnostics on every connect so the user has
                    # a clean baseline (which ports were chosen, etc.) in the
                    # log when a future silent-connection failure happens.
                    try:
                        diag = self.osc_manager.get_diagnostics() if self.osc_manager else {}
                        self.ui.log_message(
                            f"OSC diag: our_listen={diag.get('our_listen_port')} "
                            f"our_http={diag.get('our_http_phonebook_port')} "
                            f"vrc_http={diag.get('vrc_http_port')} "
                            f"vrc_osc={diag.get('vrc_osc_port')} "
                            f"udp_socket={diag.get('udp_socket_bound')}"
                        )
                    except Exception:
                        pass
                    # /avatar/change fires only when the avatar loads.
                    # If we connected mid-session we'll never see it,
                    # so probe the OSCQuery HTTP node for the current
                    # value as soon as the OSCQuery handshake settles.
                    self._schedule_avatar_id_probe()
                    # Same for the OGP control set (mode, strength, Off,
                    # Sleep): the expression menu should match the app after
                    # every reconnect.
                    try:
                        self._send_ogp_state_out()
                    except Exception:
                        pass
                    # ...and for the connected-toy parameters and the
                    # thrust counters.
                    try:
                        self.presence_send_all()
                    except Exception:
                        pass
                    try:
                        self.thrust_params_send_all()
                    except Exception:
                        pass
                    # ...and ShockOSC's feedback (shockosc_facade)
                    try:
                        self.shockosc_resend()
                    except Exception:
                        pass
                else:
                    self.ui.log_message("VRChat OSC Disconnected. Waiting for VRChat to come back...")
                    try:
                        self._params_vrchat_gone()
                    except Exception:
                        pass
                    # VRChat closed (its OSCQuery record went, or its HTTP
                    # server stopped answering) -- never just a quiet
                    # stretch: an AFK hold lets go (away_facade).
                    try:
                        self._away_vrchat_gone()
                    except Exception:
                        pass
                    # The OGP/Test release edge can never arrive on a dead
                    # link — drop the test floor so nothing stays latched
                    # at the pulse level.
                    try:
                        self.set_ogp_test_active(False)
                    except Exception:
                        pass
                    # Dump diagnostics so we can see whether packets ever
                    # arrived this session.
                    try:
                        diag = self.osc_manager.get_diagnostics() if self.osc_manager else {}
                        self.ui.log_message(
                            f"OSC diag at disconnect: packets_handled={diag.get('packets_handled')} "
                            f"phonebook_GETs={diag.get('phonebook_GETs')} "
                            f"handler_exc={diag.get('handler_exceptions')} "
                            f"session_age_s={diag.get('session_age_s')}"
                        )
                    except Exception:
                        pass
            elif msg_type == "ui_slider_update":
                device_name, value, motor_idx = data
                self._is_updating_ui = True  # Lock the UI to prevent echo loops
                try:
                    # Tell the UI to handle its own widgets
                    self.ui.update_device_visuals(device_name, motor_idx, value)
                finally:
                    self._is_updating_ui = False  # Unlock
            elif msg_type == "avatar_change":
                self._on_avatar_change(data)
                self._params_avatar_changed(data)
                # The swap reset every avatar parameter, these included.
                self.presence_send_all()
                self.thrust_params_send_all()
                # its ShockOSC groups (the Shockers page's card, the feedback)
                try:
                    self.shockosc_avatar_changed()
                except Exception as e:
                    print(f"[ShockOSC] avatar change: {e}")
            elif msg_type == "ogp_mode":
                # Expression-menu mode switch (OGP/Mode int from VRChat).
                self._on_ogp_mode_osc(data)
            elif msg_type == "ogp_test":
                # Menu Test button held/released (OGP/Test bool).
                self.set_ogp_test_active(bool(data))
            elif msg_type == "ogp_strength":
                # Menu strength dial moved (OGP/Strength float).
                self._on_ogp_strength_osc(data)
            elif msg_type == "ogp_off":
                # Menu panic-silence toggle (OGP/Off bool).
                self._on_ogp_toggle_osc("off", data)
            elif msg_type == "ogp_sleep":
                # Menu sleep toggle (OGP/Sleep bool).
                self._on_ogp_toggle_osc("sleep", data)
            elif msg_type == "away_check":
                # A parameter "Off while you're away" watches changed (AFK,
                # VRCEmote, a picked one) or the store reloaded.
                self._away_check()
            elif msg_type == "update_checked":
                # GitHub release check finished (launch or manual; see
                # _spawn_update_check). data = (info_or_none, manual).
                info, manual = data
                if info and info.get("available"):
                    latest = str(info.get("latest", ""))
                    url = str(info.get("url", ""))
                    # Remembered so the Install button doesn't have to ask
                    # GitHub a second time for what we already know.
                    self._pending_update = info
                    self.log_message(
                        f"Update available: v{latest} — get it at {url}")
                    # One-click install only when there is a verified exe
                    # to swap AND we are the kind of build that can swap
                    # it; otherwise the notice is a link.
                    can_install = bool(
                        info.get("asset")) and updater.is_self_updatable()
                    notice = getattr(self.ui, "show_update_notice", None)
                    if callable(notice):
                        notice(latest, url, can_install)
                    # ...and a window in the middle of the app, unless the
                    # user said "don't remind me" about this very version.
                    popup = getattr(self.ui, "show_update_popup", None)
                    skipped = self.get_app_setting(
                        "update_popup_skipped_version", "")
                    if callable(popup) and update_checker.should_show_popup(
                            info, manual, skipped):
                        popup(latest, __version__, url, can_install)
                elif manual:
                    # Only the button-triggered check reports negative
                    # results; the automatic launch check stays silent.
                    if info is not None:
                        self.log_message(f"You're up to date (v{__version__})")
                    else:
                        self.log_message(
                            "Update check failed — couldn't reach GitHub.")
            elif msg_type == "update_progress":
                # Download tick: (done_bytes, total_bytes). Purely cosmetic.
                # One message per 256 KiB block, so a ~40 MB release is a
                # couple of hundred events spread over several seconds —
                # nowhere near needing the haptic path's coalescing.
                done, total = data
                report = getattr(self.ui, "show_update_progress", None)
                if callable(report):
                    report(int(done), int(total))
            elif msg_type == "update_downloaded":
                # data = path_or_none. A None means the download or its
                # verification failed; the file is already cleaned up.
                self._on_update_downloaded(data)

        # Dispatch the coalesced haptic targets last — one command per motor
        # carrying the freshest value.
        for device_name, val_float, motor_index in haptic_latest.values():
            self.update_device_target(device_name, val_float, motor_index)
    
    def _steamvr_toys_event(self, handler, *args) -> None:
        """Mirror a toy event into SteamVR; a failure there must never
        break the toy pipeline, so it is logged and swallowed."""
        try:
            handler(*args)
        except Exception as e:
            self.log_message(f"[steamvr-toys] sync failed: {e}")

    def log_message(self, message: str):
        """Add a message to the log text box (main thread only).

        Before the window exists -- an init step that logs, like Friends
        when its network library doesn't load (a friend's report,
        2026-11-03: that raised and stopped Friends' setup halfway) -- the
        line goes to the debug log at once and waits for the log box,
        which _setup_components fills as soon as the UI is built."""
        try:
            debug_log.get_logger().info("%s", message)
        except Exception:
            pass
        ui = getattr(self, "ui", None)
        if ui is None:
            early = getattr(self, "_log_before_ui", None)
            if early is None:
                early = self._log_before_ui = []
            early.append(str(message))
            return
        ui.log_message(message)

    def _flush_log_before_ui(self) -> None:
        """The UI exists: show what was logged before it did."""
        early, self._log_before_ui = getattr(self, "_log_before_ui", None) or [], []
        for message in early:
            self.ui.log_message(message)
    
    # ====================
    # Facade Methods
    # Delegate to subordinate components to provide a clean single-entry API.
    # ====================

    def apply_console_visibility(self):
        """Applies the current console visibility setting via OS utilities."""
        show_console = not self.get_app_setting("hide_console", True)
        toggle_windows_console(show_console)

    def open_logs_folder(self):
        """Facade: open the folder holding the debug / crash / engine logs in
        the system file explorer, so the user can grab them for troubleshooting
        without digging through %APPDATA%. Wired to the Settings 'Open logs
        folder' button. Best-effort; Windows-first with a non-Windows fallback."""
        try:
            import debug_log
            folder = str(debug_log.log_path().parent)
        except Exception:
            from settings._paths import APPDATA_DIR
            folder = str(APPDATA_DIR)
        try:
            open_folder(folder)
            self.log_message(f"Opened logs folder: {folder}")
        except Exception as e:
            self.log_message(f"Open logs folder failed: {type(e).__name__}: {e}")

    # ==================================================================
    # Update checker — one background HTTPS request against the GitHub
    # releases API. Result always comes back through the thread_queue
    # as ("update_checked", (info_or_none, manual)); see
    # process_async_queue for the handling.
    # ==================================================================

    def _spawn_update_check(self, manual: bool = False) -> None:
        """Run update_checker.check_for_update on a daemon thread and put
        the result on the queue. Never blocks the GUI thread and never
        raises (the checker itself collapses every failure to None)."""
        def _worker(manual=manual):
            # Record which update path this build has before asking, so a
            # "why is there no Install button?" report answers itself from
            # the log instead of needing a repro.
            try:
                debug_log.get_logger().info(
                    "update check: self-update %s (frozen=%s)",
                    "available" if updater.is_self_updatable()
                    else "unavailable — notice only",
                    bool(getattr(sys, "frozen", False)))
            except Exception:
                pass
            info = update_checker.check_for_update(__version__)
            self.thread_queue.put(("update_checked", (info, manual)))
        threading.Thread(target=_worker, daemon=True,
                         name="UpdateCheck").start()

    def check_for_updates_now(self) -> None:
        """UI facade: Settings → 'Check for updates now'. Same path as
        the launch check, but negative results are reported too."""
        self.log_message("Checking GitHub for a newer release...")
        self._spawn_update_check(manual=True)

    def download_and_install_update(self) -> None:
        """UI facade: Settings → 'Download and install'. Streams the
        release exe on a daemon thread, verifying size and digest before
        anything is swapped; the result comes back through the queue as
        ("update_downloaded", path_or_none).

        Never runs twice at once — a second press while a download is in
        flight is ignored rather than racing a second temp file."""
        if self._update_download_thread is not None and \
                self._update_download_thread.is_alive():
            self.log_message("Update download already in progress...")
            return
        info = self._pending_update or {}
        asset = info.get("asset")
        if not asset:
            self.log_message(
                "No downloadable release asset — open the releases page "
                "and download it from there.")
            return
        if not updater.is_self_updatable():
            # Running from source (or a --onedir build): there is no single
            # file to replace, so say so instead of failing halfway.
            self.log_message(
                "This build can't update itself (running from source) — "
                "open the releases page instead.")
            return

        size = int(asset.get("size") or 0)
        self.log_message(
            f"Downloading {asset.get('name')} "
            f"({size // (1024 * 1024)} MB)...")

        def _worker():
            def _progress(done: int, total: int) -> None:
                self.thread_queue.put(("update_progress", (done, total)))
            path = updater.download_update(asset, progress=_progress)
            self.thread_queue.put(("update_downloaded", path))

        self._update_download_thread = threading.Thread(
            target=_worker, daemon=True, name="UpdateDownload")
        self._update_download_thread.start()

    def _on_update_downloaded(self, path: Optional[str]) -> None:
        """Download finished. On success hand the swap to the detached
        helper and quit — the helper is already waiting on our PID, so
        there is no going back once apply_update returns True."""
        if not path:
            self.log_message(
                "Update download failed (or failed verification) — "
                "nothing was changed. Try again, or download it from the "
                "releases page.")
            done = getattr(self.ui, "show_update_failed", None)
            if callable(done):
                done()
            return
        self.log_message("Update verified. Restarting to install...")
        if not updater.apply_update(path):
            self.log_message(
                "Couldn't start the update helper — nothing was changed. "
                f"The download is at {path}")
            fail = getattr(self.ui, "show_update_failed", None)
            if callable(fail):
                fail()
            return
        if updater.relaunch_after_apply():
            # Linux: the AppImage is already swapped; start the new one.
            self.request_restart()
        else:
            self.quit_app()

    # ==================================================================
    # Settings snapshots — launch-time backups of every settings JSON
    # (made once in __init__, before ModeManager loads). These facades
    # give the Settings UI its list/restore surface.
    # ==================================================================

    def get_settings_snapshots(self) -> List[Dict[str, Any]]:
        """UI facade: available settings snapshots, newest first."""
        return list_snapshots(APPDATA_DIR)

    def restore_settings_snapshot(self, name: str) -> bool:
        """UI facade: copy snapshot `name`'s files back over the live
        settings and restart the app. CRITICAL: sets _skip_shutdown_saves
        so quit_app's shutdown persistence (profiles, window geometry)
        can't re-save the dying process's in-memory state over the files
        just restored. Statistics are unaffected — stats.json is
        excluded from snapshots entirely."""
        ok = restore_snapshot(APPDATA_DIR, name)
        if not ok:
            self.log_message(f"Settings restore failed: {name}")
            return False
        self._skip_shutdown_saves = True
        self.log_message(f"Settings restored from snapshot {name} — restarting…")
        self.request_restart()
        return True

    def _update_tray_glow(self) -> None:
        """Tray-icon activity tint, riding the 1 Hz refresh_device_states
        heartbeat. Buckets the loudest live motor output into
        idle/low/mid/high and redraws the tray icon ONLY when the bucket
        changes — zero work at steady state, and a no-op whenever no
        tray icon is running (minimize-to-tray off or window visible)."""
        tray = getattr(self, "tray_icon", None)
        desktop_tray = getattr(self, "_desktop_tray", False)
        # Gate on pystray's _running, not `visible`: stop() clears only
        # _running, so a restored-from-tray icon reads visible==True
        # forever and this would keep redrawing a dead icon.
        if not desktop_tray and (
                tray is None or not getattr(tray, "_running", False)):
            return
        try:
            level = max(self.motor_router.last_outputs.values(), default=0.0)
        except Exception:
            level = 0.0
        if level <= 0.0:
            bucket = 0
        elif level < 1.0 / 3.0:
            bucket = 1
        elif level < 2.0 / 3.0:
            bucket = 2
        else:
            bucket = 3
        if bucket == getattr(self, "_tray_glow_bucket", 0):
            return
        self._tray_glow_bucket = bucket
        # Bucket color rides the value ramp (COLOR_VALUE_LO → HI blend,
        # same math as the OSC inspector); bucket 0 = the plain icon.
        tint = value_to_hex_color(bucket / 3.0) if bucket else None
        if desktop_tray:
            # The UI's tray icon: GUI thread, so no handle race either.
            try:
                self.ui.set_tray_icon(png_bytes(create_default_icon(tint=tint)))
            except Exception:
                pass
            return
        try:
            # Residual risk, accepted: pystray swaps native icon handles
            # in the ASSIGNING thread, and its own tray thread can touch
            # the same handle on rare WM_DISPLAYCHANGE/TASKBARCREATED
            # events. pystray offers no marshaling API; a collision's
            # worst case is one garbled icon paint until the next bucket
            # change, which this except also contains.
            tray.icon = create_default_icon(tint=tint)
        except Exception:
            pass

    def delete_stored_device(self, device_name: str):
        """Forget a toy entirely — removes its shared wiring, its feel entry
        in every mode, and its row in the global known-toys registry. To use
        this toy again, reconnect it."""
        self.mode_manager.delete_device(device_name)
        self.mode_manager.known_devices.forget(device_name)
        # And the router's runtime state: a stale >0 last_outputs entry
        # would keep the settling tick alive forever and book phantom
        # on-time against the deleted toy in the statistics.
        self.motor_router.forget_device(device_name)
        # Its "connected" avatar parameter, if it had one, goes false.
        self.presence_sync()

        # Remove from UI via the framework-agnostic facade
        self.ui.remove_device_frame(device_name)

        self.log_message(f"Deleted stored toy: {device_name}")
    
    def get_profile_config(self, device_name: str, key: str, default=None):
        """Get a specific config value for a device from current profile using mode_manager"""
        return self.mode_manager.get_profile_config(device_name, key, default)
    
    def get_app_setting(self, key: str, default: Any = None):
        """Facade method for UI to safely read app settings."""
        if hasattr(self.mode_manager.app_settings, 'get'):
            return self.mode_manager.app_settings.get(key, default)
        return self.mode_manager.app_settings.settings.get(key, default)
    
    def set_app_setting(self, key: str, value: Any):
        """Facade method for UI to safely update app settings."""
        self.mode_manager.app_settings.set(key, value)

    def _get_toy_antistuck(self) -> Dict[str, Any]:
        """The toys' anti-stuck (the Toys page), read from app settings
        into the `{enabled, active_s, peaked_s}` dict the motor router
        expects. Threaded into `reevaluate_state` each tick; a few dict
        reads on the GUI thread, so it holds the latency budget. Each toy's
        own switch is read by the router from its wiring; the suits, the
        trackers and the PSVR2 have their own (antistuck.py)."""
        return antistuck.from_app(self.get_app_setting)

    # ==================================================================
    # Feature toggles — Settings → Features panel uses these to gate the
    # optional subsystems (Intiface toy comms, the OSC Inspector, the 518
    # router fallback). Each toggle starts/stops the matching engine so a
    # disabled feature actually frees its threads.
    # ==================================================================

    FEATURE_KEYS = (
        "feature_osc_inspector",
        "feature_intiface",
        "feature_osc_router_518",
        "feature_statistics",
        "feature_pishock",
        "feature_bhaptics",
        "feature_owo",
        "feature_trackers",
        "feature_psvr2",
        "feature_coyote",
        "feature_friends",
        "feature_params",
    )

    # Features that start switched off. Shockers and the suits do: this
    # edition is toys-first, and someone without the hardware should never
    # meet the page.
    _FEATURE_DEFAULT_OFF = frozenset({"feature_pishock", "feature_bhaptics", "feature_owo",
                                      "feature_trackers", "feature_psvr2",
                                      "feature_coyote",
                                      "feature_params"})

    # Features only Windows can have: PSVR2Toolkit (and its DLL) is Windows
    # only. Elsewhere they're treated like FEATURES_NOT_YET -- always off,
    # not in Settings → Features nor "What are you here for?".
    FEATURES_WINDOWS_ONLY: frozenset = frozenset({"feature_psvr2"})

    # Features this build carries but doesn't offer yet: always off whatever
    # was saved, and missing from Settings → Features and "What are you here
    # for?" -- so their pages, Home rows and engines never come up. The suits
    # waited here for a release of their own (Blise's call, 2026-10-28: not
    # with Friends and Avatar Remote) and come back in the next one
    # (2026-11-03, his bHaptics suit confirmed working). Empty for now.
    FEATURES_NOT_YET: frozenset = frozenset()

    def _features_unavailable(self) -> frozenset:
        """Not offered here: FEATURES_NOT_YET, plus the Windows-only ones
        on any other system."""
        if sys.platform == "win32":
            return self.FEATURES_NOT_YET
        return self.FEATURES_NOT_YET | self.FEATURES_WINDOWS_ONLY

    def get_feature_enabled(self, key: str) -> bool:
        if key in self._features_unavailable():
            return False
        return bool(self.get_app_setting(key, key not in self._FEATURE_DEFAULT_OFF))

    def get_feature_flags(self) -> Dict[str, bool]:
        unavailable = self._features_unavailable()
        return {k: self.get_feature_enabled(k) for k in self.FEATURE_KEYS
                if k not in unavailable}

    def set_feature_enabled(self, key: str, enabled: bool) -> None:
        if key in self._features_unavailable():
            return                      # a tester's saved switch stays as it was
        enabled = bool(enabled)
        self.set_app_setting(key, enabled)
        try:
            self._apply_feature_state(key, enabled)
        except Exception as e:
            self.log_message(f"Feature toggle '{key}' apply error: {e}")
        # A suit's or the shockers' "connected" parameters come and go with
        # their feature (off: each said false once).
        self.presence_sync()
        # Sync the sidebar visibility so disabled features hide their nav entry.
        if self.ui is not None:
            try:
                self.ui.apply_feature_visibility()
            except Exception:
                pass

    def _apply_feature_state(self, key: str, enabled: bool) -> None:
        """Start or stop the background subsystem behind a feature toggle."""
        if key == "feature_osc_inspector":
            # Pure UI / debug feature — refresh loop checks the flag itself.
            pass
        elif key == "feature_osc_router_518":
            if enabled:
                self.router518.start()
                self.log_message(
                    f"518 router fallback ON (subscribing at {ROUTER_HOST}:{ROUTER_PORT})")
            else:
                self.router518.stop()
                self.log_message("518 router fallback OFF")
        elif key == "feature_pishock":
            self._pishock_feature_changed(enabled)
        elif key == "feature_bhaptics":
            self._bhaptics_feature_changed(enabled)
        elif key == "feature_owo":
            self._owo_feature_changed(enabled)
        elif key == "feature_trackers":
            self._trackers_feature_changed(enabled)
        elif key == "feature_psvr2":
            self._psvr2_feature_changed(enabled)
        elif key == "feature_coyote":
            self._coyote_feature_changed(enabled)
        elif key == "feature_friends":
            self._friends_feature_changed(enabled)
        elif key == "feature_params":
            self._params_feature_changed(enabled)
        elif key == "feature_statistics":
            # Off deletes everything recorded (the Settings switch asks
            # first); on starts recording afresh.
            self._stats_set_enabled(enabled)
        elif key == "feature_intiface":
            # Intiface toy communication. Turning it off disconnects any
            # active session and the auto-connect loop short-circuits on the
            # flag, so no reconnection happens until the user re-enables it.
            if enabled:
                self._ensure_auto_connect_running()
            else:
                if (self.haptic_engine
                        and self.haptic_engine.is_connected
                        and self.async_loop):
                    try:
                        asyncio.run_coroutine_threadsafe(
                            self.haptic_engine.async_disconnect(),
                            self.async_loop,
                        )
                    except Exception as e:
                        self.log_message(f"Intiface disconnect failed: {e}")
    
    def get_detected_zones(self) -> Dict[str, List[str]]:
        """Facade method for UI to safely read detected zones from the Central Store."""
        return store.get_detected_zones()
    
    def update_device_config(self, device_name: str, key: str, value):
        """Update a config value for a device in current profile using mode_manager"""
        self.mode_manager.update_device_config(device_name, key, value)

    def _wake_routing(self) -> None:
        """Something changed that the router must see: run the routing tick
        now if it is asleep. Safe from any thread (the OSC server's, a
        friend link's) -- the flag flip is atomic under the GIL and the tick
        itself runs on the UI thread. While awake this is one attribute
        read, so the hot path can call it on every packet."""
        if self._routing_asleep:
            self._routing_asleep = False
            self.ui.schedule_callback(0, self._routing_wake_now)

    def _routing_next_delay(self, needs_tick: bool, interval: int) -> int:
        """The routing tick's next delay. Busy: the full rate. Nothing moved
        and every output rests at zero: sleep ROUTER_IDLE_MS instead of
        polling -- saying so BEFORE the last look at the flag, so a packet
        that lands in between still wakes the tick (_wake_routing). No added
        latency, only fewer wakeups (ARCHITECTURE.md, "Latency budget")."""
        if needs_tick:
            return interval
        self._routing_asleep = True
        if self._needs_recalculation:
            self._routing_asleep = False
            return interval
        return ROUTER_IDLE_MS

    def _routing_wake_now(self) -> None:
        tick = getattr(self, "_routing_tick", None)
        if tick is not None:
            self._routing_gen += 1          # the sleeping chain's callback retires
            tick()

    def _routing_schedule(self, delay_ms: float) -> None:
        """Arm the routing tick's next beat `delay_ms` from now (UI thread).
        Each call starts a new generation, so an older beat already on its
        way to the UI thread does nothing."""
        self._routing_gen += 1
        gen = self._routing_gen
        self._routing_due = time.perf_counter() + delay_ms / 1000.0
        alarm = getattr(self, "_routing_alarm", None)
        if alarm is None:
            self.ui.schedule_callback(int(round(delay_ms)),
                                      lambda: self._routing_beat(gen))
            return
        self._routing_alarm_gen = gen
        alarm.set(delay_ms)

    def _routing_alarm_rang(self) -> None:
        """The alarm's thread: hand the beat to the UI thread, where the tick
        runs, stamped with the generation the alarm was armed for."""
        gen = self._routing_alarm_gen
        self.ui.schedule_callback(0, lambda: self._routing_beat(gen))

    def _routing_beat(self, gen: int) -> None:
        tick = getattr(self, "_routing_tick", None)
        if tick is not None and gen == self._routing_gen:
            tick()

    def force_recalculate(self, dispatch_direct: bool = False):
        """Forces the router to recalculate output based on current state and new UI configs.

        Reads from whichever profile the manager considers *active* — an avatar
        profile when the current VRChat avatar has one bound, otherwise the
        selected global profile.

        `dispatch_direct` controls how the resulting per-motor targets reach the
        engine. The live routing tick passes ``True`` to hand them straight to
        ``update_device_target`` on the GUI thread, skipping the ~50 ms UI-queue
        hop (``QUEUE_POLL_RATE_MS``) that otherwise sits between the router and
        the engine — that hop was the single biggest avoidable chunk of
        end-to-end latency. UI-triggered recalcs (config edits, profile
        switches) keep the default ``False`` so they still flow through the
        queue and inherit its ordering/echo-suppression semantics.
        """
        if not (hasattr(self, 'motor_router') and hasattr(self, 'osc_manager')):
            return
        params, _version, zones = store.snapshot()
        active = self.mode_manager.get_active_profile_dict()
        if active is None:
            return
        updates = self.motor_router.reevaluate_state(
            active, params, zones=zones,
            sps_sources=self._get_sps_source_map(),
            antistuck=self._get_toy_antistuck(),
        )
        for device_name, target_val, motor_idx in updates:
            if dispatch_direct:
                # Hot path: we're already on the GUI thread (routing tick), so
                # call straight through instead of round-tripping the value
                # through thread_queue only to drain it on the same thread up to
                # QUEUE_POLL_RATE_MS later. update_device_target is a thread-safe
                # engine dict write plus a GUI-thread vibe-meter update.
                self.update_device_target(device_name, target_val, motor_idx)
            else:
                self.thread_queue.put(("osc_haptic_update", (device_name, target_val, motor_idx)))
        # Optional per-motor OSC-out mirror: push each motor's computed
        # value back to VRChat as an avatar parameter. Independent of toy
        # connection / mute — it reflects the contact, not the device.
        #
        # Driven by the router's CONTACT stream, not `updates`, for two
        # reasons. It must not carry the global strength or the chain's
        # Output band: an avatar visual driven from this would otherwise
        # dim when the strength slider moves and jump to a toy's 20 %
        # floor. And it needs its own change debounce, because in Off the
        # toy value is pinned at 0 — riding `updates` would freeze the
        # mirror exactly when the panic switch is on.
        for device_name, motor_idx, contact_val in \
                self.motor_router.consume_contact_updates():
            self._send_motor_param_out(active.get(device_name),
                                       motor_idx, contact_val)
        # A recalc from outside the routing tick (a config edit, the strength
        # slider, a replay frame) may have started output while the tick
        # sleeps: wake it, so the smoothing tails and the anti-stuck cutoff
        # run at the full rate. From the tick itself it is awake: a no-op.
        self._wake_routing()

    def _send_motor_param_out(self, device_config, motor_idx: int, value: float) -> None:
        """Mirror a motor's computed 0..1 output to a VRChat avatar parameter
        when this motor has param-out configured (Home → a toy → per-motor
        "Mirror to VRChat parameter"). Fire-and-forget OSC send — no queue
        hop, no ack — so it holds the latency budget. No-op when OSC is down
        or the motor has no param-out address; never raises into the routing
        tick. `send_parameter` applies its own per-address rate limit, so
        rapid changes stay bounded on the wire."""
        osc = getattr(self, "osc_manager", None)
        if osc is None or not getattr(osc, "is_connected", False):
            return
        try:
            resolved = resolve_param_out(device_config, motor_idx, value)
            if resolved is None:
                return
            address, send_value = resolved
            osc.send_parameter(address, send_value)
        except Exception as e:
            self.log_message(f"Motor param-out send failed: {e}")

    def toggle_osc_debugger(self, *args):
        """Toggle the OSC debugger on/off (accepts *args for safe UI toggle compatibility)"""
        self.is_debugging_osc = not self.is_debugging_osc
        if self.is_debugging_osc:
            self.ui.log_message("OSC Debugger Started")
        else:
            self.ui.log_message("OSC Debugger Stopped")
        
        # Update button appearance to reflect current state
        self.ui.update_osc_debugger_button(self.is_debugging_osc)

    def refresh_debugger_ui(self):
        """Refresh the debugger display at 10Hz (100ms intervals).

        The body must never kill the loop: the reschedule runs in `finally`
        (an unhandled exception in a QTimer slot would otherwise silently end
        this chain for the rest of the session)."""
        try:
            self._refresh_debugger_ui_body()
        except Exception:
            debug_log.get_logger().exception("refresh_debugger_ui failed")
        finally:
            # Schedule the next refresh (throttled to save UI thread).
            self.ui.schedule_callback(UI_REFRESH_RATE_MS, self.refresh_debugger_ui)

    def _refresh_debugger_ui_body(self):
        # Keep the status pill honest: a handshake alone shows yellow
        # ("NO DATA"); green needs a packet inside the last few seconds
        # (osc_link_state.LIVE_WINDOW_S). Change-gated — this rides the
        # 10 Hz tick, so an unchanged state must cost two attribute reads.
        state = self.get_osc_link_state()
        listening = self.is_osc_listening()
        if (state, listening) != getattr(self, "_last_osc_link_state", None):
            self._last_osc_link_state = (state, listening)
            port = None
            try:
                port = int(getattr(self.osc_manager, "local_listen_port", 0) or 0) or None
            except Exception:
                pass
            if hasattr(self.ui, "update_osc_link_state"):
                self.ui.update_osc_link_state(state, port, listening)

        # Update SPS Zones Status
        if hasattr(self, 'osc_manager'):
            fresh_zones = store.get_detected_zones()
            orifices = fresh_zones.get("Orifices", [])
            penetrators = fresh_zones.get("Penetrators", [])
            touch = fresh_zones.get("Touch", [])
            # Built with VRCFury's haptics switched off: plugs and sockets
            # without contacts, so nothing here could ever react.
            haptics_off = sps3_zone.haptics_disabled(
                store.get_values((sps3_zone.HAPTICS_DISABLED_PARAM,))
                .get(sps3_zone.HAPTICS_DISABLED_PARAM))

            # Change tracker — per-bucket tuples, not a flat concatenation,
            # so a name moving between zone types still registers as a change.
            current_state = (tuple(orifices), tuple(penetrators), tuple(touch),
                             haptics_off)

            # Only update UI if the zones have actually changed to avoid flickering
            if not hasattr(self, '_last_detected_zones') or self._last_detected_zones != current_state:
                self._last_detected_zones = current_state

                # Update text with proper newlines
                sps_text = (
                    f"Orifices: {', '.join(orifices) if orifices else 'None'}\n\n"
                    f"Penetrators: {', '.join(penetrators) if penetrators else 'None'}"
                )
                if touch:
                    sps_text += f"\n\nTouch zones: {', '.join(touch)}"
                if haptics_off:
                    sps_text = (
                        "This avatar was built with VRCFury's haptics "
                        "switched off, so it sends no contacts. In Unity, "
                        "tick Tools > VRCFury > Settings > Enable SPS "
                        "Haptics and upload it again.\n\n" + sps_text)
                self.ui.update_sps_status(sps_text)

        if getattr(self, 'is_debugging_osc', False) and hasattr(self, 'osc_manager'):
            # Get search filter
            search_query = self.ui.get_osc_search_query()

            lines = []  # list of (addr_prefix, val_str, hex_color) triplets
            # Sort alphabetically, using Central Store for thread-safe data
            for addr, val in sorted(store.get_all_parameters().items()):
                if search_query in addr.lower():
                    # Cleanly format floats to 4 decimal places, leave bools/ints alone
                    if isinstance(val, float):
                        val_str = f"{val:.4f}"
                    else:
                        val_str = str(val)

                    color = value_to_hex_color(val)
                    lines.append((addr, val_str, color))

            if not lines and search_query:
                debug_data = [("No parameters match your search.", "", COLOR_TEXT_MUTED)]
            elif not lines:
                debug_data = [("Waiting for OSC data...", "", COLOR_TEXT_MUTED)]
            else:
                debug_data = lines

            # Push to the UI as a list of (text, color) tuples
            self.ui.update_debugger_display(debug_data)

        # The diagnostics panel self-skips when it isn't the active view,
        # so this is cheap when the user is elsewhere.
        if hasattr(self.ui, "refresh_osc_diagnostics_view"):
            self.ui.refresh_osc_diagnostics_view()

    def get_osc_status_snapshot(self) -> Dict[str, Any]:
        """Quick snapshot of the VRChat OSC link's state for the sidebar
        pill's tooltip. UI gets primitives only — never reaches into
        self.osc_manager directly."""
        mgr = getattr(self, "osc_manager", None)
        connected = bool(mgr and getattr(mgr, "is_connected", False))
        port = None
        try:
            port = int(getattr(mgr, "local_listen_port", 0) or 0) or None
        except Exception:
            port = None
        try:
            packets = int(store.get_packets_received())
        except Exception:
            packets = 0
        return {"connected": connected, "port": port, "packets": packets,
                "link_state": self.get_osc_link_state()}

    def get_setup_status(self) -> Dict[str, bool]:
        """Facade for Home's getting-started checklist: the three
        things that have to line up before a toy responds.

        * ``osc``   -- VRChat's OSC is actually delivering data, not just
          handshaken (a silent link would otherwise tick green while the
          toys do nothing).
        * ``zones`` -- the current avatar exposes at least one OGB / SPS
          zone.
        * ``toy``   -- at least one toy is connected.

        Cheap enough for the UI tick: an attribute read, a copy of the
        detected-zone lists (not the whole parameter store) and a name set.
        """
        try:
            osc = self.get_osc_link_state() in ("live", "live_router")
        except Exception:
            osc = False
        try:
            zones = any(store.get_detected_zones().values())
        except Exception:
            zones = False
        try:
            toy = bool(self.get_connected_device_names())
        except Exception:
            toy = False
        return {"osc": osc, "zones": zones, "toy": toy}

    def toggle_network_bind(self, value: bool):
        """Handle network bind toggle from Settings UI."""
        self.mode_manager.app_settings.update_setting("bind_all_interfaces", value)
        self.ui.log_message("Network bind changed. PLEASE RESTART APP to apply.")

    # ---- Haptic engine facades ----

    def save_profiles(self):  # Facade -> mode_manager.save_profiles()
        self.mode_manager.save_profiles()

    def load_profiles(self) -> Dict[str, Any]:  # Facade -> mode_manager.load_profiles()
        return self.mode_manager.load_profiles()
    
    def _on_closing(self):
        """Handle window close event: either minimize to tray or fully quit."""
        to_tray = self.get_app_setting("minimize_to_tray", False)
        try:
            debug_log.get_logger().info(
                "window close requested (minimize_to_tray=%s)", to_tray
            )
        except Exception:
            pass
        if to_tray:
            self.minimize_to_tray()
        else:
            self.quit_app()
            
    def minimize_to_tray(self):
        """Hides the UI and spawns the system tray icon in a background thread."""
        # Stop any replay first: hiding the window would leave it driving
        # hardware from recorded data with the "live OSC paused" banner
        # out of sight and no visible way to stop it.
        try:
            self.stop_replay()
        except Exception:
            pass
        if sys.platform != "win32":
            self._minimize_to_desktop_tray()
            return
        import pystray  # Windows only; see _minimize_to_desktop_tray
        self.ui.hide_window()

        image = create_default_icon()
        menu = pystray.Menu(
            pystray.MenuItem("Show OscGoesPurrr", self.restore_from_tray, default=True),
            pystray.MenuItem("Quit", self.quit_from_tray)
        )
        self.tray_icon = pystray.Icon("OscGoesPurrr", image, "OscGoesPurrr", menu)
        # Fresh icon is untinted — reset the glow bucket so the 1 Hz
        # heartbeat's change gate starts from a matching state.
        self._tray_glow_bucket = 0

        # pystray blocks, so we must run it in a daemon thread
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def restore_from_tray(self, icon, item):
        """Restores the UI from the system tray (thread-safe)."""
        icon.stop()
        # Drop the reference: pystray's stop() clears _running but not
        # `visible`, so a kept reference would read as a live icon to
        # the tray-glow heartbeat forever. Plain attribute store —
        # atomic under the GIL, safe from the tray thread.
        self.tray_icon = None
        self._tray_glow_bucket = 0
        self.ui.show_window()

    def quit_from_tray(self, icon, item):
        """Fully shuts down the app from the system tray (thread-safe)."""
        icon.stop()
        self.ui.schedule_on_main_thread(self.quit_app)

    def _minimize_to_desktop_tray(self):
        """Linux: the tray icon is the UI's (Qt's), not pystray's — the
        AppImage carries no GTK bindings for pystray, and its X11 fallback
        finds no tray on Wayland. A desktop without any tray gets the
        window minimized instead of hidden: hidden with no icon would leave
        the app running with no way back to it."""
        if self.ui.show_tray_icon(png_bytes(create_default_icon()),
                                  APP_NAME,
                                  self._restore_from_desktop_tray,
                                  self._quit_from_desktop_tray):
            self._desktop_tray = True
            self._tray_glow_bucket = 0
            self.ui.hide_window()
        else:
            self.ui.minimize_window()

    def _restore_from_desktop_tray(self):
        self._desktop_tray = False
        self._tray_glow_bucket = 0
        self.ui.hide_tray_icon()
        self.ui.show_window()

    def _quit_from_desktop_tray(self):
        self._desktop_tray = False
        self.ui.hide_tray_icon()
        self.quit_app()

    def request_restart(self):
        """UI facade: run the normal clean shutdown, then relaunch the
        app. Used after a settings restore, so every module reads the
        restored files from scratch. (Settings → Appearance no longer
        needs it: mode and colour change in the running app.) The spawn
        happens in run() only after the Qt loop has fully exited (see
        utilities.relaunch_self)."""
        self._relaunch_requested = True
        self.quit_app()

    def quit_app(self):
        """Executes the final, clean shutdown sequence."""
        try:
            debug_log.get_logger().info("quit_app() called — beginning clean shutdown")
        except Exception:
            pass
        self.log_message("Shutting down...")
        # Shutdown persistence — skipped entirely right after a snapshot
        # restore (see restore_settings_snapshot): the dying process
        # would otherwise re-save its in-memory state over the files
        # just copied back from the snapshot.
        skip_saves = getattr(self, "_skip_shutdown_saves", False)
        if not skip_saves:
            # window_geometry too, for an older version opened later.
            for key, value in (("window_geometry", self.ui.get_geometry()),
                               ("window_state", self.ui.get_window_state())):
                if value:
                    self.mode_manager.app_settings.update_setting(key, value)

            self.save_profiles()

        # Stop any active replay so the store's live-input lock is
        # released (harmless at shutdown, but keeps the invariant clean).
        try:
            self.stop_replay()
        except Exception:
            pass

        # Tell the avatar no toy is connected any more, while the OSC link
        # is still up.
        try:
            self.presence_shutdown()
        except Exception:
            pass
        # ...and that nothing is being counted any more (the pace goes to 0).
        try:
            self.thrust_params_shutdown()
        except Exception:
            pass
        # Stop following VRChat's log.
        try:
            self._people_shutdown()
        except Exception:
            pass

        # Let go of any button a friend holds on your avatar.
        try:
            self._params_shutdown()
        except Exception:
            pass
        # Tell friends we're going (they stop being driven at once), close
        # the Friends link.
        try:
            self._friends_shutdown()
        except Exception:
            pass

        # End anything a shocker is still doing and close the USB link.
        try:
            self._pishock_shutdown()
        except Exception:
            pass

        # Zero the bHaptics suit and let it go; stop OWO and tell My OWO
        # we've left.
        try:
            self._suits_shutdown()
        except Exception:
            pass

        # Leave the PSVR2 headset's motor off and let the toolkit go.
        try:
            self._psvr2_shutdown()
        except Exception:
            pass

        # Every Coyote's strength to 0, then let go.
        try:
            self._coyote_shutdown()
        except Exception:
            pass

        # Take the toys off SteamVR's device list and close the bridge.
        try:
            self._steamvr_toys_shutdown()
        except Exception:
            pass

        # Polite unsubscribe from the 518 router (its TTL covers us anyway).
        try:
            self.router518.stop()
        except Exception:
            pass

        # Close any active session file with a footer + final flush.
        # Best-effort: if the worker thread is wedged this just times
        # out and the file is what it is.
        try:
            self._session_stop_for_shutdown()
        except Exception:
            pass

        # Finalize the usage-statistics session (records it + flushes
        # stats.json) while the state is still coherent, before the
        # engines are torn down below. Deliberately NOT gated on
        # skip_saves: stats.json is excluded from settings snapshots
        # (it's usage history, not settings — see settings_snapshots.
        # _EXCLUDE), so a restore never touches it and this flush can't
        # overwrite anything restored.
        try:
            self._stats_shutdown()
        except Exception:
            pass

        # Write the last of the log (Friends and the shockers are closed by
        # now, so whatever they said on the way out is in it). Like
        # stats.json, it's history, not settings: not gated on skip_saves.
        try:
            self._event_log_shutdown()
        except Exception:
            pass

        # Cleanly disconnect Intiface so its log doesn't show an abrupt
        # websocket drop and so it stops scanning when we leave. Best-effort
        # with a short timeout — daemon-killing the async thread on exit is
        # the safe fallback if something hangs.
        try:
            if (self.async_loop and self.haptic_engine
                    and self.haptic_engine.is_connected):
                future = asyncio.run_coroutine_threadsafe(
                    self.haptic_engine.async_disconnect(),
                    self.async_loop,
                )
                future.result(timeout=2.0)
        except Exception:
            pass

        # Hard safety net for integrated mode: make sure any intiface-engine we
        # spawned is stopped even if we weren't "connected" at quit (e.g. it
        # launched but its websocket never came up). The Windows Job Object
        # would also kill it when our process exits; this just doesn't wait.
        try:
            if self.haptic_engine:
                self.haptic_engine.release_managed_server()
        except Exception:
            pass

        # Stop the VRChat OSC manager so its mDNS records are torn down and
        # its sockets released before the process exits. Cheap; the manager's
        # stop() is idempotent.
        try:
            mgr = getattr(self, "osc_manager", None)
            if mgr is not None:
                mgr.stop()
        except Exception:
            pass

        # The routing tick's beat stops last: no beat may reach a UI being
        # torn down.
        alarm = getattr(self, "_routing_alarm", None)
        if alarm is not None:
            alarm.close()

        self.ui.shutdown()

    # Engine-specific facade methods live in `controllers/` mixin modules
    # (IntifaceFacade, OscFacade, ModesFacade, ...). The mixins assume
    # `self.mode_manager`, the engine attributes and `self.osc_manager`
    # exist on the host controller.

    def run(self):
        """Start the Three-Pillar application"""
        # Start async loop in background thread
        self.start_async_loop()

        # Wait for the worker thread to publish its event loop, with a timeout
        # so a stuck worker doesn't hang startup forever.
        if not self._loop_ready.wait(timeout=5.0):
            self.log_message("Async worker did not start within 5s; continuing anyway")

        # Start auto-connect if enabled. The idempotent guard re-checks the
        # feature flag and is_connected (single source of truth is haptic_engine),
        # and prevents stacking duplicate reconnect loops.
        self._ensure_auto_connect_running()

        # Decoupled routing tick. The rate is user-tunable in Settings
        # (router_poll_rate_hz, default 60 Hz); falls back to the
        # ROUTER_POLL_RATE_MS constant if the setting is missing or
        # malformed. Time-constant math (decay_tau / attack_ms /
        # release_ms) is wall-clock-based so changing the rate at
        # runtime never requires recalibrating tau values.
        #
        # The Tune view's pattern generator is pull-based — the router
        # samples it on each tick — so we keep the tick firing whenever
        # Tune has a motor subscribed even if VRChat is silent.
        def routing_tick():
            # The whole body is guarded and the reschedule lives in
            # `finally`: one unhandled exception must not end this chain for
            # the rest of the session — a dead routing tick doesn't just stop
            # fresh routing, it disables the needs_settling / anti-stuck
            # HARDWARE-SAFETY ticks while the engine keeps commanding the
            # last non-zero targets.
            started = time.perf_counter()
            needs_tick = True           # an exception below keeps the full rate
            try:
                needs_tick = getattr(self, '_needs_recalculation', False)
                if not needs_tick and hasattr(self, 'motor_router'):
                    try:
                        needs_tick = self.motor_router.has_tune_subscription()
                    except Exception:
                        pass
                # A friend's auto mode plays on this PC: it moves every tick.
                if not needs_tick and hasattr(self, 'friends_need_tick'):
                    try:
                        needs_tick = self.friends_need_tick()
                    except Exception:
                        pass
                # Hardware safety: keep ticking while ANY motor output is
                # non-zero, regardless of which page the UI shows (the UI
                # trace subscriptions pause while hidden, so they no longer
                # accidentally guarantee this). Smoothing tails settle and
                # the anti-stuck cutoff fires on these ticks; once every
                # output rests at zero the idle ticking stops again.
                if not needs_tick and hasattr(self, 'motor_router'):
                    try:
                        needs_tick = self.motor_router.needs_settling()
                    except Exception:
                        pass
                # Session logging samples on every tick — keep the recompute
                # firing so the motor broadcast hits the logger consistently
                # at the configured router rate, even when VRChat is silent.
                if not needs_tick and hasattr(self, 'is_session_logging_active'):
                    try:
                        if self.is_session_logging_active():
                            needs_tick = True
                    except Exception:
                        pass
                if needs_tick:
                    self._needs_recalculation = False
                    # Direct dispatch: skip the UI queue so the freshly computed
                    # target reaches the engine this tick, not up to 50 ms later.
                    self.force_recalculate(dispatch_direct=True)
                # After recompute, hand the OGB snapshot to the session
                # logger if it's recording. The logger's internal
                # change-diff drops the OGB event when nothing changed, so
                # idle ticks are cheap.
                if hasattr(self, 'is_session_logging_active'):
                    try:
                        if self.is_session_logging_active():
                            self._session_sample_tick()
                    except Exception:
                        pass
            except Exception:
                debug_log.get_logger().exception("routing_tick failed")
            finally:
                # Re-read the rate on each tick so a Settings change takes
                # effect on the very next reschedule with no restart.
                try:
                    hz = int(self.get_app_setting("router_poll_rate_hz", 60))
                    hz = max(10, min(240, hz))
                    interval = 1000.0 / hz
                except Exception:
                    interval = ROUTER_POLL_RATE_MS
                delay = self._routing_next_delay(needs_tick, interval)
                if delay == interval:
                    # The next beat counts from when this one was due (from
                    # its start if a wake ran it), so neither the tick's own
                    # time nor the hand-over to this thread slows the rate.
                    due = self._routing_due
                    base = (due if due is not None and 0.0 <= started - due < interval / 1000.0
                            else started)
                    delay = max(1.0, (base + interval / 1000.0 - time.perf_counter()) * 1000.0)
                self._routing_schedule(delay)

        # Periodically check for UI updates from async thread. Same rule as
        # routing_tick: the reschedule always runs — this pump carries every
        # cross-thread status/device event, and one malformed message must
        # not silently kill it.
        def check_queue():
            try:
                self.process_async_queue()
            except Exception:
                debug_log.get_logger().exception("check_queue failed")
            finally:
                self.ui.schedule_callback(QUEUE_POLL_RATE_MS, check_queue)

        # Slow heartbeat that re-syncs the per-toy connect dots from
        # the engine's current device list. Defensive against rare
        # event-loss paths where an Intiface device gets dropped or
        # re-added without firing our usual `device_added` /
        # `device_removed` callbacks (e.g. silent BLE re-pair). Cheap
        # at 1 Hz — just a dict comparison + a stylesheet write.
        def refresh_device_states():
            try:
                if self.ui is not None:
                    self.ui.update_stored_devices_ui()
                # Tray-icon glow rides the same heartbeat; it self-guards
                # when no tray icon is running and only redraws when the
                # output bucket actually changes.
                self._update_tray_glow()
            except Exception:
                pass
            # Usage statistics ride the same 1 Hz heartbeat — one cheap
            # sample per second, off every routing hot path. The facade
            # guards its own body so a stats bug can't kill this pump.
            self._stats_sample_tick()
            # The thrust counters and the VRChat-log tagging follow the
            # sample they depend on; both guard their own bodies too.
            self._thrust_params_tick()
            self._people_tick()
            self.ui.schedule_callback(1000, refresh_device_states)

        # Register clean shutdown handler to auto-save profiles
        self.ui.set_close_handler(self._on_closing)

        self.ui.schedule_callback(UI_REFRESH_RATE_MS, check_queue)

        # Start the routing tick loop
        self._routing_tick = routing_tick
        self._routing_alarm = PreciseAlarm(self._routing_alarm_rang,
                                           name="OGP routing tick")
        self._routing_schedule(ROUTER_POLL_RATE_MS)

        # Start the device-state heartbeat (1 Hz).
        self.ui.schedule_callback(1000, refresh_device_states)

        # If the user has opted into auto-starting session logging on
        # launch, open a session file now. No-op otherwise.
        try:
            self._session_auto_start_if_configured()
        except Exception as e:
            self.log_message(f"Session logger auto-start error: {e}")

        # Boot OSC server 500ms after UI launches to prevent freezing
        if self.mode_manager.app_settings.settings.get("auto_connect_osc", True):
            self.ui.schedule_callback(OSC_BOOT_DELAY_MS, self.toggle_osc_connection)

        # 518 router fallback keep-alive. Safe to start before the OSC
        # server binds — the loop parks while the port is still 0.
        if self.get_feature_enabled("feature_osc_router_518"):
            self.router518.start()

        # GitHub update check — one fire-and-forget HTTPS request a few
        # seconds after boot (daemon thread; result rides thread_queue,
        # so startup never waits on the network).
        if self.get_app_setting("update_check_enabled", True):
            self.ui.schedule_callback(3000, self._spawn_update_check)

        # "What are you here for?", once (a new install, or the first
        # launch with the question), then "What's new" when this is the
        # first launch after an update. One window at a time: What's new
        # waits for the question, and an update offer that arrives while
        # either is open waits for both. Then the guided tour, once: a new
        # install's starts when the question closes, an older install is
        # offered it (a bar over the page, not a window).
        self.ui.schedule_callback(
            1200, lambda: (self.interests_on_launch(), self.whats_new_on_launch(),
                           self.tour_on_launch()))

        # Start the OSC debugger UI refresh loop
        self.refresh_debugger_ui()

        # Run GUI event loop on main thread
        self.ui.run()

        # Deferred self-relaunch (Settings → Appearance profile switch).
        # Runs only after the event loop has exited and quit_app's clean
        # shutdown released the OSC/UDP sockets and mDNS advertisement,
        # so the new instance never races this one.
        if getattr(self, "_relaunch_requested", False):
            relaunch_self()


def _ask_switch_to_open_window() -> bool:
    """OGP is already open: ask. True = the open one was brought to the
    front and this one should quit."""
    from PySide6.QtWidgets import QApplication, QMessageBox
    qapp = QApplication.instance() or QApplication(sys.argv)
    box = QMessageBox()
    box.setIcon(QMessageBox.Warning)
    box.setWindowTitle(APP_NAME)
    box.setText("OscGoesPurrr is already open.")
    box.setInformativeText(
        "Two windows get in each other's way: both talk to the same toys, "
        "VRChat's OSC and your Friends ID, so things stop working and it gets "
        "confusing fast.\n\nSwitch to the window that is open?")
    switch = box.addButton("Switch to it", QMessageBox.AcceptRole)
    box.addButton("Open a second one anyway", QMessageBox.DestructiveRole)
    box.setDefaultButton(switch)
    box.exec()
    if box.clickedButton() is not switch:
        return False
    if sys.platform == "win32":
        try:      # let the open window come to the front (Windows' focus rule)
            import ctypes
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        except Exception:
            pass
    link_handoff.send_to_running(link_handoff.SHOW)
    qapp.processEvents()
    return True


if __name__ == "__main__":
    # Set up durable logging + crash handlers FIRST, so even a failure during
    # app construction lands in the log file (the windowed build has no console).
    debug_log.setup_logging()
    # Before any window, so the taskbar shows OGP's icon (utilities).
    set_windows_app_id()
    # A clicked invite link (ogp://friend/...) starts OGP with the link as
    # its argument. When OGP is already running, hand the link to it and
    # quit; otherwise this OGP opens it once its window is up.
    startup_link = link_handoff.link_from_argv(sys.argv)
    if startup_link and link_handoff.send_to_running(startup_link):
        sys.exit(0)
    # Opened a second time: switch to the open window, or knowingly run two
    # (with a banner that says so -- toys, OSC and Friends trip over each
    # other between two windows).
    second = False
    if not startup_link and link_handoff.another_running():
        if _ask_switch_to_open_window():
            sys.exit(0)
        second = True
    try:
        app = OscGoesPurrrApp()
        if second:
            app.ui.show_second_window_banner()
        if startup_link:
            app.thread_queue.put(("friends", ("open_link", startup_link)))
        app.run()
    except BaseException:
        debug_log.get_logger().critical("fatal error in __main__", exc_info=True)
        raise
