"""OSC controller facade.

Mixin: VRChat OSC connection lifecycle + diagnostics. Composed into
OscGoesPurrrApp. Relies on `self.osc_manager`, `self.log_message`,
`self.ui`, `self.mode_manager`, `self.thread_queue`."""

import threading
from typing import Any, Dict, List

from avatar_height import KEYS as _HEIGHT_KEYS
from constants import (
    OGP_MODE_PARAMETER,
    OGP_OFF_PARAMETER,
    OGP_SLEEP_PARAMETER,
    OGP_STRENGTH_PARAMETER,
    OGP_TEST_PARAMETER,
)
from vrchat_osc import VRChatOSCManager


class OscFacade:

    def _osc_flow_state(self):
        """Reception snapshot for the 518 fallback ladder, or None when no
        OSC manager exists yet. Called on the fallback's own thread every
        couple of seconds — plain attribute reads, no locking, no I/O."""
        manager = getattr(self, "osc_manager", None)
        if manager is None:
            return None
        try:
            return manager.get_flow_state()
        except Exception:
            return None

    def get_osc_link_state(self) -> str:
        """Facade: truthful link classification for the status pill
        (osc_link_state module). Rides the periodic UI tick — attribute
        reads only, no locking, no I/O."""
        manager = getattr(self, "osc_manager", None)
        if manager is None:
            return "disconnected"
        try:
            return manager.get_link_state()
        except Exception:
            return "disconnected"

    def is_osc_listening(self) -> bool:
        """Facade: whether the OSC manager is up -- connected to VRChat or
        still looking for it. False only when nothing will connect by
        itself (auto-connect off, or the manager was stopped), which is
        the one time the sidebar shows a Connect button. Rides the UI
        tick: one attribute read."""
        manager = getattr(self, "osc_manager", None)
        return bool(manager is not None
                    and getattr(manager, "is_listening", False))

    def get_osc_diagnostics(self) -> Dict[str, Any]:
        """Facade: dump VRChat OSC manager diagnostics. Empty dict when the
        manager isn't running yet. UI panels (or the user manually triggering
        a dump) can show this to debug the 'connected but silent' failure."""
        if not getattr(self, "osc_manager", None):
            return {}
        try:
            diag = self.osc_manager.get_diagnostics()
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}"}
        # Fold in which 518 tier we're on, so "silent but still receiving"
        # reads as the fallback working rather than as a mystery.
        fallback = getattr(self, "router518", None)
        if fallback is not None:
            try:
                diag["router518"] = fallback.get_state()
            except Exception:
                pass
        return diag

    def log_osc_diagnostics(self) -> None:
        """Dump the OSC diagnostics dict to the in-app log on demand.
        Useful while reproducing the silent-connection bug."""
        diag = self.get_osc_diagnostics()
        if not diag:
            self.log_message("OSC diag: manager not running")
            return
        self.log_message(
            "OSC diag: " + ", ".join(f"{k}={v}" for k, v in diag.items())
        )

    def get_osc_event_log(self) -> List[str]:
        """Facade: snapshot of the OSC manager's event ring buffer."""
        mgr = getattr(self, "osc_manager", None)
        if mgr is None:
            return []
        try:
            return mgr.get_event_log()
        except Exception:
            return []

    def get_osc_other_clients(self) -> Dict[str, Dict[str, Any]]:
        """Facade: which non-VRChat OSCQuery clients have we seen this session."""
        mgr = getattr(self, "osc_manager", None)
        if mgr is None:
            return {}
        try:
            return mgr.get_other_clients()
        except Exception:
            return {}

    def force_osc_rehandshake(self) -> None:
        """Facade: manually fire a re-poll of VRChat's OSCQuery endpoint and
        a fresh handshake ping. Wired to the 'Force re-handshake' button on
        the OSC Diagnostics panel — try this when packets stop flowing and
        you don't want to flip Disconnect/Connect to test if VRChat will
        resume sending."""
        mgr = getattr(self, "osc_manager", None)
        if mgr is None:
            self.log_message("Force re-handshake: OSC manager not running")
            return
        self.log_message("Force re-handshake: re-polling VRChat OSCQuery...")
        try:
            mgr._reprobe_silent_connection()
        except Exception as e:
            self.log_message(f"Force re-handshake failed: {type(e).__name__}: {e}")

    def force_osc_reregister_mdns(self) -> None:
        """Facade: rip our mDNS advertisement and re-publish under a fresh
        unique name. The strongest non-destructive recovery for the
        'connected but silent' bug — forces VRChat's OSCQuery client cache
        to enumerate us as a brand-new client and re-query our phonebook.
        Wired to the 'Re-publish mDNS' button on the Diagnostics panel."""
        mgr = getattr(self, "osc_manager", None)
        if mgr is None:
            self.log_message("Re-publish mDNS: OSC manager not running")
            return
        self.log_message("Re-publish mDNS: unregistering and re-advertising under a fresh name...")
        try:
            ok = mgr.reregister_mdns()
            if ok:
                self.log_message("Re-publish mDNS: done. Wait ~5s for VRChat to re-query us.")
            else:
                self.log_message("Re-publish mDNS: completed with errors — see OSC Diagnostics log.")
        except Exception as e:
            self.log_message(f"Re-publish mDNS failed: {type(e).__name__}: {e}")

    def open_osc_log_folder(self) -> None:
        """Facade: open the directory containing the persistent OSC log file
        in the system file explorer. Wired to the 'Open log folder' button."""
        mgr = getattr(self, "osc_manager", None)
        path = mgr.get_log_file_path() if mgr is not None else None
        if not path:
            self.log_message("Open log folder: no log path available (appdata denied?)")
            return
        try:
            import os as _os
            from utilities import open_folder
            folder = _os.path.dirname(path)
            self.log_message(f"OSC log file: {path}")
            open_folder(folder)
        except Exception as e:
            self.log_message(f"Open log folder failed: {type(e).__name__}: {e}")
    
    def on_osc_message(self, address: str, value):
        """Acts as a trigger ping when new UDP data arrives. Sets a flag to
        batch rapid updates. Runs on the OSC UDP server thread — anything
        beyond a flag/queue-put belongs on the GUI side of thread_queue."""
        self._needs_recalculation = True
        # The routing tick sleeps while nothing moves: this packet wakes it
        # (one attribute read while it is awake).
        if getattr(self, "_routing_asleep", False):
            self._wake_routing()
        # A contact the PiShock rules watch goes out on this packet, not
        # on the router's next poll.
        wake = getattr(self, "_pishock_on_osc", None)
        if wake is not None:
            wake(address)
        # ...and so does a contact either suit reads.
        suits = getattr(self, "_suits_on_osc", None)
        if suits is not None:
            suits(address)
        # ...and the PSVR2 headset's contact.
        psvr2 = getattr(self, "_psvr2_on_osc", None)
        if psvr2 is not None:
            psvr2(address)
        # ...and the Coyotes' contacts.
        coyote = getattr(self, "_coyote_on_osc", None)
        if coyote is not None:
            coyote(address)
        # ...and ShockOSC's settings, kept in step with the Shockers'
        # behaviours (a queue put; shockosc_sync)
        shockosc = getattr(self, "_shockosc_on_osc", None)
        if shockosc is not None:
            shockosc(address, value)
        # The menu's Friends submenu goes out to the friend on this packet.
        friends = getattr(self, "_friends_on_osc", None)
        if friends is not None:
            friends(address, value)
        # ... and its Avatar Remote slots to the avatar's own parameters.
        slots = getattr(self, "_params_menu_on_osc", None)
        if slots is not None:
            slots(address, value)
        # AFK (or a picked parameter) holding everything off: one set
        # lookup here, the hold itself on the GUI thread (away_facade).
        away = getattr(self, "_away_on_osc", None)
        if away is not None:
            away(address, value)
        # VRChat reports the freshly-loaded avatar's ID via /avatar/change.
        # The OSC layer strips the leading slash, so we see "avatar/change".
        if address == "avatar/change":
            self.thread_queue.put(("avatar_change", str(value) if value is not None else ""))
        # Your height and the world's say on it (/avatar/eyeheight...): the
        # Avatar Remote page's Height box keeps it (height_facade).
        elif address in _HEIGHT_KEYS:
            height = getattr(self, "_height_on_osc", None)
            if height is not None:
                height(address, value)
        # Expression-menu control parameters (see constants OGP_*).
        elif address == OGP_MODE_PARAMETER:
            self.thread_queue.put(("ogp_mode", value))
        elif address == OGP_TEST_PARAMETER:
            self.thread_queue.put(("ogp_test", bool(value)))
        elif address == OGP_STRENGTH_PARAMETER:
            self.thread_queue.put(("ogp_strength", value))
        elif address == OGP_OFF_PARAMETER:
            self.thread_queue.put(("ogp_off", bool(value)))
        elif address == OGP_SLEEP_PARAMETER:
            self.thread_queue.put(("ogp_sleep", bool(value)))

    def toggle_osc_connection(self):
        """Toggles the VRChat OSC connection on and off safely (non-blocking)."""
        if hasattr(self, 'osc_manager') and self.osc_manager and self.osc_manager.is_connected:
            # --- Disconnect Path ---
            self.log_message("Disconnecting VRChat OSC...")
            try:
                self.osc_manager.stop()
            except Exception:
                pass
            self.osc_manager.is_connected = False
            self.ui.update_osc_status(False)
            # Not listening any more: an AFK hold could never end, so it
            # lets go here as when VRChat closes (away_facade).
            gone = getattr(self, "_away_vrchat_gone", None)
            if gone is not None:
                gone()
        else:
            # --- Connect Path ---
            self.log_message("Starting VRChat OSC server...")
            self.ui.update_osc_status(False)  # Reset UI to waiting state
            
            # Rebuild manager for a clean socket state
            bind_all = self.mode_manager.app_settings.settings.get("bind_all_interfaces", True)
            self.osc_manager = VRChatOSCManager(local_listen_port=0, bind_all_interfaces=bind_all)
            self.osc_manager.global_osc_callback = self.on_osc_message
            self.osc_manager.on_connected = lambda ports: self.thread_queue.put(
                ("osc_status", (True, ports.get("local_listen_port")))
            )
            self.osc_manager.on_disconnected = lambda: self.thread_queue.put(
                ("osc_status", (False, self.osc_manager.local_listen_port if self.osc_manager else None))
            )
            
            # Run startup in a background thread to prevent UI lockup
            threading.Thread(target=self.osc_manager.start, daemon=True).start()


    def toggle_osc_auto_connect(self):
        """Handle OSC auto-connect checkbox toggle from UI"""
        if not self.ui.get_osc_auto_connect_enabled():
            # Checkbox unchecked - disable OSC auto connect
            self.mode_manager.app_settings.set("auto_connect_osc", False)
            self.log_message("VRChat OSC Auto connect disabled")
        else:
            # Checkbox checked - enable OSC auto connect
            self.mode_manager.app_settings.set("auto_connect_osc", True)
            self.log_message("VRChat OSC Auto connect enabled")
            # If OSC server is not running, start it
            if self.osc_manager:
                try:
                    self.osc_manager.start()
                except Exception:
                    pass  # Server may already be running
