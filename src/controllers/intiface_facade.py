"""Buttplug/Intiface facade mixin — the original backend's UI-facing call
surface, extracted from main.py so it follows the same recipe as every
other backend (ARCHITECTURE.md "How to add a new haptic backend").

Covers: the engine's asyncio loop bootstrap, connect/disconnect (manual +
auto-reconnect retry loop), the periodic device rescan loop, one-shot
scans, per-toy test pulses and session mutes, per-motor linear-actuator
config sync, hot target dispatch into the engine, and the status
snapshots the UI polls.

Host attributes assumed (provided by OscGoesPurrrApp):
  * ``haptic_engine`` (HapticEngine), ``motor_router`` (MotorRouter)
  * ``async_loop`` / ``async_thread`` / ``_loop_ready`` — the engine's
    asyncio loop thread (bootstrapped here via ``start_async_loop``)
  * ``thread_queue`` — cross-thread event queue drained by main
  * ``mode_manager`` + ``save_profiles()`` / ``_seed_known_devices()``
    and the mode facade's ``get_master_scale()`` / ``is_ogp_test_active()``
  * ``ui`` (OscGoesPurrrUI) and ``log_message()``
  * ``auto_connect_enabled`` / ``auto_refresh_enabled`` flags and the
    ``_auto_connect_task`` / ``_auto_refresh_task`` future slots
  * ``_muted_devices`` (set), ``_is_updating_ui`` (bool)
  * ``get_feature_enabled()`` / ``set_app_setting()``
  * ``toy_sounds_on_devices_changed()`` (ToySoundsFacade)
"""

import asyncio
import threading
import time
from typing import Any, Dict, List, Tuple

import antistuck
import debug_log
from constants import (
    AUTO_REFRESH_RATE_S, TOY_SCAN_MAX_GAP_S, TOY_SCAN_QUIET_S, TOY_SCAN_SECONDS,
    TOY_SEARCH_RATE_RANGE, TOY_SEARCH_RATE_S,
)
from intiface_external import normalize_address


class IntifaceFacade:

    # ------------------------------------------------------------------
    # Engine loop bootstrap
    # ------------------------------------------------------------------

    def start_async_loop(self):
        """Start the asyncio event loop in a separate thread"""
        def run_loop():
            # Create new event loop for this thread
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

            self.async_loop = loop
            # Surface otherwise-hidden async failures (fire-and-forget task
            # exceptions, etc.) into the debug log.
            debug_log.install_asyncio_handler(loop)
            # Tell the main thread the loop is ready; `run()` waits on this
            # instead of polling-sleeping until self.async_loop becomes non-None.
            self._loop_ready.set()

            try:
                # Run the haptic engine async worker (main hardware loop)
                loop.run_until_complete(self.haptic_engine.async_worker())
            except BaseException:
                # If the hardware loop ever dies, the toy pipeline goes silent
                # with no visible error under the windowed build — log it.
                debug_log.get_logger().critical(
                    "haptic async_worker exited unexpectedly", exc_info=True
                )
            finally:
                loop.close()

        # Start async thread
        self.async_thread = threading.Thread(target=run_loop, daemon=True)
        self.async_thread.start()

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    def update_connection_status(self, connected: bool, server: str):
        """Update connection UI elements (main thread only)"""
        # Sync with haptic engine (haptic_engine.is_connected is now the single source of truth)
        if self.haptic_engine:
            self.haptic_engine.mark_connected(connected)

        # Update UI via ui component
        self.ui.update_connection_status(connected, server)

        # Toys arrive and leave with the connection; a manual Disconnect
        # comes straight here rather than through the queue.
        self.toy_sounds_on_devices_changed()
        self.presence_on_devices_changed()

        if connected:
            # Kick off the periodic rescan so toys powered on AFTER connect get
            # discovered automatically. This is the single choke point for "we
            # just connected" regardless of path (manual button, auto-connect,
            # or reconnect-after-drop) — previously only the manual button
            # started it, so a startup auto-connect never rescanned and newly
            # powered-on toys never appeared without a manual reconnect.
            # A fresh toy server is the first reason to expect a toy.
            self.note_toy_search_wanted()
            self._ensure_auto_refresh_running()
        else:
            # Disconnected — including an unexpected engine/websocket drop. Make
            # sure the auto-reconnect retry loop is running. The helper is
            # idempotent and re-checks auto_connect_enabled itself, so a rapid
            # disconnect/reconnect flap can't stack duplicate reconnect loops.
            self._ensure_auto_connect_running()

    def _ensure_auto_refresh_running(self) -> None:
        """Start the periodic device-rescan loop if auto-refresh is enabled and
        it isn't already running. Idempotent — safe to call on every connect."""
        if not (self.auto_refresh_enabled and self.async_loop):
            return
        task = self._auto_refresh_task
        if task is not None and not task.done():
            return  # already running
        try:
            self._auto_refresh_task = asyncio.run_coroutine_threadsafe(
                self._async_auto_refresh_loop(),
                self.async_loop,
            )
        except Exception as e:
            self.log_message(f"Failed to start auto refresh: {e}")

    def _ensure_auto_connect_running(self) -> None:
        """Start the auto-reconnect retry loop if it should run and isn't
        already. Idempotent: safe to call from every disconnect / enable path,
        so an unexpected drop (or a flap) can never stack duplicate reconnect
        loops that would race async_connect() — which, in integrated mode, could
        spawn duplicate engine processes."""
        if not (self.auto_connect_enabled
                and self.get_feature_enabled("feature_intiface")
                and self.async_loop
                and self.haptic_engine
                and not self.haptic_engine.is_connected):
            return
        task = self._auto_connect_task
        if task is not None and not task.done():
            return  # already retrying
        try:
            self._auto_connect_task = asyncio.run_coroutine_threadsafe(
                self._async_auto_connect_loop(),
                self.async_loop,
            )
        except Exception as e:
            self.log_message(f"Failed to start auto connect: {e}")

    def toggle_auto_connect(self):
        """Handle auto-connect checkbox toggle from UI"""
        if not self.ui.get_auto_connect_enabled():
            # Checkbox unchecked - disable auto connect
            self.auto_connect_enabled = False
            self.mode_manager.app_settings.set("auto_connect", False)
            self.log_message("Auto connect disabled")
            if self._auto_connect_task:
                try:
                    self._auto_connect_task.cancel()
                except Exception:
                    pass
                self._auto_connect_task = None
        else:
            # Checkbox checked - enable auto connect
            self.auto_connect_enabled = True
            self.mode_manager.app_settings.set("auto_connect", True)
            self.log_message("Auto connect enabled")
            # If not connected, start the retry loop (idempotent guard).
            self._ensure_auto_connect_running()

    async def _async_attempt_connection(self):
        """Attempt to connect to Intiface once. Returns True if successful."""
        try:
            await self.haptic_engine.async_connect()
            self._intiface_problem = None
            return True
        except FileNotFoundError as e:
            # Permanent until the user acts (missing built-in engine binary):
            # retrying every 2s would just spam the log forever. Surface the
            # actionable message once and pause auto-connect for this session.
            # The flag is in-memory only (not persisted), so a manual Connect —
            # or relaunch after dropping the binary / switching to External
            # mode — resumes normally.
            self.log_message(f"{e}")
            self.log_message(
                "Auto-connect paused — fix the above, then click Connect "
                "(or toggle Auto Connect off/on)."
            )
            self.auto_connect_enabled = False
            return False
        except Exception as e:
            if self._intiface_too_old(e) and not str(e):
                why = "no answer to OGP's hello"       # the handshake's timeout
            else:
                why = str(e) or type(e).__name__
            self.log_message(f"Connection attempt failed: {why}")
            self._intiface_failure_hint(e)
            return False

    @staticmethod
    def _intiface_too_old(error: Exception) -> bool:
        """Intiface took the connection but didn't finish OGP's hello: what an
        Intiface Central older than 3.0 does with the Buttplug v4 handshake
        OGP speaks. Seen on Blise's iPhone (Central 2.6.7, 2026-11-03): the
        websocket opened, the hello timed out after 30 s -- a bare timeout,
        no message -- and the phone's server went to Error and refused
        connections after that. A websocket that never opens is a
        ButtplugConnectorError instead, never this. OGP doesn't speak the
        older protocol (his call, same day: updating the app fixed it)."""
        if type(error).__name__ == "ButtplugHandshakeError":
            return True
        if isinstance(error, (TimeoutError, asyncio.TimeoutError)):
            return True
        return "version" in str(error).lower()

    # What to do about a failed connect to an Intiface we don't run, said
    # once per launch and case (the retry loop fails every 2 s).
    _HINT_OLD = (
        "Intiface at {addr} took the connection but didn't answer OGP's "
        "hello: Intiface Central older than 3.0 does that. Update it (on a "
        "phone, from its app store), then start its server again.")
    _HINT_TYPED = (
        "Nothing answers at {addr}. On the phone, in Intiface Central: "
        "Settings → Listen on all network interfaces on, then Start "
        "Server. Keep the app open and the phone on this PC's network.")
    _HINT_AUTO = (
        "No Intiface Central found yet. Start it on this PC — or on a "
        "phone on the same network: Settings → Intiface Engine says how.")

    def _intiface_target(self) -> str:
        """host:port of the Intiface last dialled ("" if none yet)."""
        engine = getattr(self, "haptic_engine", None)
        try:
            return str((engine.get_intiface_link_info() or {}).get("target") or "")
        except Exception:
            return ""

    def _intiface_failure_hint(self, error: Exception) -> None:
        try:
            if self.get_app_setting("use_integrated_intiface", True):
                return
            address = str(self.get_app_setting("intiface_address", "") or "")
        except Exception:
            return
        target = self._intiface_target() or address
        if self._intiface_too_old(error):
            # Kept until a connect works or the address changes: once that
            # server is known to be too old, its refusals afterwards (it
            # stops listening after the failed hello) mean the same thing.
            self._intiface_problem = (target, "old")
            key, hint = "old:" + target, self._HINT_OLD.format(addr=target or "that address")
        elif getattr(self, "_intiface_problem", None) and self._intiface_problem[0] == target:
            return
        elif address:
            key, hint = "typed:" + address, self._HINT_TYPED.format(addr=address)
        else:
            key, hint = "auto", self._HINT_AUTO
        said = getattr(self, "_intiface_hints_said", None)
        if said is None:
            said = self._intiface_hints_said = set()
        if key not in said:
            said.add(key)
            self.log_message(hint)

    async def _async_auto_connect_loop(self):
        """Background task that retries connection every 2 seconds.

        First attempt fires immediately so a freshly-launched Intiface gets
        picked up without the 2-second sleep delay; subsequent retries pace
        themselves between attempts.
        """
        first_iteration = True
        while (self.auto_connect_enabled
               and self.get_feature_enabled("feature_intiface")
               and not self.haptic_engine.is_connected):
            if not first_iteration:
                await asyncio.sleep(2.0)
            first_iteration = False
            if not (self.auto_connect_enabled
                    and self.get_feature_enabled("feature_intiface")
                    and not self.haptic_engine.is_connected):
                break
            try:
                success = await self._async_attempt_connection()
                if success:
                    self.log_message("Auto-connect: Successfully connected!")
            except Exception:
                pass  # Errors are logged in _async_attempt_connection

    def connect_to_intiface(self):
        """Handle connection button click - connects/disconnects from main thread"""
        if not self.haptic_engine or not self.async_loop:
            return

        # Refuse to dial out when the Intiface feature has been turned off in
        # Settings → Features. (Disconnect still works so the user can hang
        # up an active session even if they then disable the feature.)
        if (not self.haptic_engine.is_connected
                and not self.get_feature_enabled("feature_intiface")):
            self.log_message("Intiface feature is disabled in Settings → Features.")
            return

        # Use haptic_engine.is_connected directly as the source of truth
        if not self.haptic_engine.is_connected:
            # Connect when clicked (if not already connected)
            try:
                self.log_message("Connecting to Intiface...")
                # Schedule the async connect to run in the async thread
                future = asyncio.run_coroutine_threadsafe(
                    self.haptic_engine.async_connect(),
                    self.async_loop
                )
                # Wait for result with a timeout
                future.result(timeout=5)
                self.log_message("Connected to Intiface successfully")

                # Start the periodic rescan loop (guarded; update_connection_status
                # also calls this when the connection_status event lands, so the
                # helper de-dupes).
                self._ensure_auto_refresh_running()
            except Exception as e:
                error_msg = f"Connection failed: {e}"
                self.log_message(error_msg)
                self.update_connection_status(False, "")
        else:
            # Disconnect when clicked (if connected).
            #
            # Stop auto-refresh and auto-connect for the rest of this
            # session FIRST — the flags are in-memory and safe to clear
            # regardless of whether the disconnect RPC below succeeds. The
            # old ordering cleared them only after a successful
            # future.result(), so a slow/wedged disconnect left
            # auto-connect armed and update_connection_status immediately
            # re-dialed the session the user just hung up. We deliberately
            # do NOT persist these to disk: the user's long-term
            # preferences in app_settings stay True, so the next launch
            # starts fresh — a manual Disconnect means "stop doing that
            # now", not "change my configuration".
            self.auto_refresh_enabled = False
            if self._auto_refresh_task:
                try:
                    self._auto_refresh_task.cancel()
                except Exception:
                    pass
                self._auto_refresh_task = None

            self.auto_connect_enabled = False
            if self._auto_connect_task:
                try:
                    self._auto_connect_task.cancel()
                except Exception:
                    pass
                self._auto_connect_task = None

            try:
                future = asyncio.run_coroutine_threadsafe(
                    self.haptic_engine.async_disconnect(),
                    self.async_loop
                )
                future.result(timeout=2)
                self.update_connection_status(False, "")
            except Exception as e:
                # Visible instead of the old silent pass — a failed/slow
                # disconnect otherwise looked like a dead button.
                self.log_message(f"Disconnect failed (or timed out): {e}")

    def set_haptic_connected(self, connected: bool) -> None:
        """Facade: keep the haptic engine's connection flag in sync with the
        VRChat OSC link. Setter-only so the UI never holds the object."""
        if hasattr(self, 'haptic_engine') and self.haptic_engine:
            self.haptic_engine.mark_connected(connected)

    def set_intiface_integrated(self, enabled: bool) -> None:
        """Facade for the Settings → Intiface Engine toggle. Persists the
        choice, pushes the new provisioning mode to the engine, and — if a
        session is live — bounces the connection so the new backend takes
        effect immediately (the running server can't be swapped under an open
        websocket). UI passes a bool only; it never touches the engine."""
        enabled = bool(enabled)
        self.set_app_setting("use_integrated_intiface", enabled)
        mode = "integrated" if enabled else "external"
        if self.haptic_engine:
            self.haptic_engine.set_connection_mode(mode)
        self.log_message(
            "Intiface engine mode: "
            + ("Built-in (no Intiface Central needed)" if enabled
               else "External (run Intiface Central yourself)")
        )

        self._reconnect_intiface("the new engine mode")

    def _reconnect_intiface(self, what: str) -> None:
        """Bounce a live session so a changed engine mode or address takes
        effect at once (the running link can't be re-pointed under an open
        websocket). Not connected: the next connect picks it up by itself."""
        if not (self.haptic_engine and self.haptic_engine.is_connected and self.async_loop):
            return
        self.log_message(f"Reconnecting Intiface to apply {what}…")
        try:
            future = asyncio.run_coroutine_threadsafe(
                self.haptic_engine.async_disconnect(), self.async_loop
            )
            future.result(timeout=6)
        except Exception as e:
            self.log_message(f"Disconnect during Intiface switch failed: {e}")
        # update_connection_status restarts the auto-reconnect loop when
        # auto-connect is on; only kick a manual attempt when it isn't, so we
        # never fire two overlapping connects.
        self.update_connection_status(False, "")
        if not self.auto_connect_enabled and self.get_feature_enabled("feature_intiface"):
            try:
                asyncio.run_coroutine_threadsafe(
                    self._async_attempt_connection(), self.async_loop
                )
            except Exception as e:
                self.log_message(f"Reconnect during Intiface switch failed: {e}")

    def get_intiface_address(self) -> str:
        """Where a user-run Intiface is: "" = found by itself."""
        return str(self.get_app_setting("intiface_address", "") or "")

    def set_intiface_address(self, text: str) -> Tuple[bool, str]:
        """Facade for Settings → Intiface Engine's address box. Returns
        (True, stored form) -- "" for "find it by itself" -- or (False,
        why) and changes nothing. A new address reconnects at once when
        the user-run Intiface is in use."""
        address = normalize_address(text)
        if address is None:
            return False, ("Not an address. Try 192.168.1.50, or leave it "
                           "empty.")
        if address == self.get_intiface_address():
            return True, address
        self.set_app_setting("intiface_address", address)
        if self.haptic_engine:
            self.haptic_engine.set_intiface_address(address)
        self._intiface_hints_said = set()
        self._intiface_problem = None
        self.log_message(
            f"Intiface address: {address}" if address
            else "Intiface address: found by itself (this PC or your network)")
        if not self.get_app_setting("use_integrated_intiface", True):
            self._reconnect_intiface("the new address")
        return True, address

    def get_intiface_link_status(self) -> Dict[str, Any]:
        """For Settings → Intiface Engine: built-in or not, connected or
        not, the typed address, and -- for a user-run Intiface -- what is
        being dialled and what the network shows (primitives only)."""
        engine = getattr(self, "haptic_engine", None)
        info: Dict[str, Any] = {}
        if engine is not None:
            try:
                info = dict(engine.get_intiface_link_info() or {})
            except Exception:
                info = {}
        info["built_in"] = bool(self.get_app_setting("use_integrated_intiface", True))
        info["connected"] = bool(engine is not None and engine.is_connected)
        info["address"] = self.get_intiface_address()
        info.setdefault("found", [])
        # OGP keeps trying by itself: the sidebar's pill says SEARCHING and
        # offers no Connect (Blise's call, 2026-11-03).
        try:
            feature = bool(self.get_feature_enabled("feature_intiface"))
        except Exception:
            feature = True
        info["looking"] = bool(not info["built_in"] and not info["connected"]
                               and getattr(self, "auto_connect_enabled", False)
                               and feature)
        # The Intiface there answered but is older than 3.0 (_intiface_too_old).
        problem = getattr(self, "_intiface_problem", None)
        info["too_old"] = bool(
            not info["built_in"] and not info["connected"] and problem
            and problem[0] and problem[1] == "old"
            and problem[0] in (info.get("target"), info["address"]))
        return info

    # ------------------------------------------------------------------
    # Device scanning (one-shot + periodic auto-refresh)
    # ------------------------------------------------------------------

    def toggle_auto_refresh(self):
        """Handle auto-refresh checkbox toggle from UI"""
        if not self.ui.get_auto_refresh_enabled():
            # Checkbox unchecked - disable auto refresh
            self.auto_refresh_enabled = False
            self.mode_manager.app_settings.set("auto_refresh", False)
            self.log_message("Auto refresh disabled")
            if self._auto_refresh_task:
                # Cancel any pending scan task
                self._auto_refresh_task.cancel()
                self._auto_refresh_task = None
        else:
            # Checkbox checked - enable auto refresh
            self.auto_refresh_enabled = True
            self.mode_manager.app_settings.set("auto_refresh", True)
            self.log_message("Auto refresh enabled")
            # If already connected, start the periodic scanning loop
            if self.haptic_engine and self.haptic_engine.is_connected and self.async_loop:
                try:
                    self._auto_refresh_task = asyncio.run_coroutine_threadsafe(
                        self._async_auto_refresh_loop(),
                        self.async_loop
                    )
                except Exception as e:
                    self.log_message(f"Failed to start auto refresh: {e}")

    async def _async_start_scanning(self):
        """Start scanning for devices without connecting (just scan)"""
        if not self.haptic_engine or getattr(self, "_toy_scanning", False):
            return                      # one scan at a time (Scan now, the loop)
        self._toy_scanning = True
        try:
            await self._async_scan_once()
        finally:
            self._toy_scanning = False

    async def _async_scan_once(self):
        try:
            # Snapshot the pre-scan device set so we can diff after.
            known_devices = set(self.haptic_engine.list_connected_device_names())

            # Run a one-shot scan through the engine facade.
            await self.haptic_engine.async_start_scan(scan_seconds=TOY_SCAN_SECONDS)

            # Snapshot every connected device (primitives only) and pick out
            # the new ones — never reach into buttplug_client here.
            snapshot = self.haptic_engine.snapshot_discovered_devices()
            new_devices = {
                idx: info for idx, info in snapshot.items()
                if info.get("name") not in known_devices
            }

            if new_devices:
                new_names = {info.get("name") for info in new_devices.values()}
                self.log_message(f"Auto-refresh found new devices: {new_names}")

                # Push new devices to UI
                self.thread_queue.put(("devices_found", new_devices))

                # Refresh stored devices UI to include new devices
                self.thread_queue.put(("stored_devices_refresh", None))

        except Exception as e:
            self.log_message(f"Scan error: {e}")

    def note_toy_search_wanted(self) -> None:
        """Facade: there is a reason to expect a toy about now -- the toy
        server just came up, a toy dropped, or the user opened the window.
        While no toy is connected, the next scan starts at once instead of
        when its pause is over. Cheap and safe from any thread."""
        self._toy_scan_soon = True

    def get_toy_scan_interval(self) -> int:
        """Seconds from one scan to the next while no toy is connected."""
        lo, hi = TOY_SEARCH_RATE_RANGE
        try:
            value = int(self.get_app_setting("toy_scan_interval_s", TOY_SEARCH_RATE_S))
        except (TypeError, ValueError, AttributeError):
            value = TOY_SEARCH_RATE_S
        return max(lo, min(hi, value))

    def set_toy_scan_interval(self, seconds: int) -> None:
        lo, hi = TOY_SEARCH_RATE_RANGE
        self.set_app_setting("toy_scan_interval_s", max(lo, min(hi, int(seconds))))

    def _no_toys(self) -> bool:
        try:
            return not self.haptic_engine.list_connected_device_names()
        except Exception:
            return False

    def _toy_scan_pause(self) -> float:
        """Seconds to rest between two scans, decided by what is at stake.

        A toy is connected: AUTO_REFRESH_RATE_S, as ever -- a scan shares
        the radio with that toy's link, and its latency comes first.
        No toy is connected: the user's interval (minus the scan itself,
        so a scan STARTS every that many seconds)."""
        if self._no_toys():
            return max(1.0, self.get_toy_scan_interval() - TOY_SCAN_SECONDS)
        return AUTO_REFRESH_RATE_S

    def _toy_scan_waits(self, rested: float) -> bool:
        """True while a due background scan should wait for the toys to
        pause: a scan takes radio time from the toys' own links, and a link
        that falls behind queues the levels unseen (constants.
        TOY_SCAN_QUIET_S). Never while no toy is connected, never while a
        toy that was here this launch is missing (the scan is how it comes
        back), never past TOY_SCAN_MAX_GAP_S since the last scan."""
        if self._no_toys() or rested >= TOY_SCAN_MAX_GAP_S:
            return False
        if self._note_toys_seen():
            return False
        ask = getattr(self.haptic_engine, "seconds_since_toys_buzzed", None)
        try:
            age = ask() if callable(ask) else None
        except Exception:
            return False
        return age is not None and age < TOY_SCAN_QUIET_S

    def _note_toys_seen(self) -> set:
        """Remember every toy connected this launch; returns the ones that
        were and aren't now (the scan loop calls it every second)."""
        try:
            here = set(self.haptic_engine.list_connected_device_names())
        except Exception:
            return set()
        seen = getattr(self, "_toys_seen", set()) | here
        self._toys_seen = seen
        return seen - here

    def get_toy_scan_status(self) -> Dict[str, Any]:
        """For the Toys page's "Next scan in 4 s": whether the toy server is up,
        whether the app looks by itself, a scan running, when the next
        one starts (seconds, None while nothing is scheduled) and whether
        a due scan waits for the toys to pause."""
        eng = getattr(self, "haptic_engine", None)
        up = bool(eng is not None and getattr(eng, "is_connected", False))
        auto = bool(getattr(self, "auto_refresh_enabled", False))
        at = getattr(self, "_toy_scan_next_at", None)
        next_in = (max(0, round(at - time.monotonic()))
                   if up and auto and at is not None else None)
        return {"up": up, "auto": auto, "scanning": bool(getattr(self, "_toy_scanning", False)),
                "next_in": next_in,
                "waiting": bool(up and auto and getattr(self, "_toy_scan_waiting", False))}

    async def _async_auto_refresh_loop(self):
        """Background task for periodic device scanning.

        Ticks once a second and scans when the current pause is over,
        rather than sleeping the whole pause: the pause can shorten while
        we wait (the only toy drops, the user opens the window), and the
        search should start then, not up to half a minute later."""
        rested = 0.0
        while self.auto_refresh_enabled and self.haptic_engine.is_connected:
            await asyncio.sleep(1.0)
            rested += 1.0
            self._note_toys_seen()
            pause = self._toy_scan_pause()
            now = getattr(self, "_toy_scan_now", False)       # Scan now
            soon = getattr(self, "_toy_scan_soon", False) and self._no_toys()
            if rested < pause and not now and not soon:
                self._toy_scan_next_at = time.monotonic() + (pause - rested)
                self._toy_scan_waiting = False
                continue
            if not now and not soon and self._toy_scan_waits(rested):
                self._toy_scan_next_at = None      # due: scans once the toys pause
                self._toy_scan_waiting = True
                continue
            self._toy_scan_waiting = False
            self._toy_scan_now = self._toy_scan_soon = False
            rested = 0.0
            self._toy_scan_next_at = None
            if self.auto_refresh_enabled and self.haptic_engine.is_connected:
                try:
                    await self._async_start_scanning()
                except Exception as e:
                    pass  # Errors are logged in _async_start_scanning

    def scan_for_toys(self) -> None:
        """Facade: trigger an immediate one-shot rescan for newly powered-on
        toys (a manual "scan now"). Fire-and-forget so the UI never blocks.
        Complements the periodic auto-refresh loop for users who don't want to
        wait up to AUTO_REFRESH_RATE_S after switching a toy on. No-op (with a
        hint) when not connected. UI calls this facade — never the engine."""
        if not (self.async_loop and self.haptic_engine and self.haptic_engine.is_connected):
            self.log_message("Scan for toys: connect to Intiface first.")
            return
        self.log_message("Scanning for new toys…")
        task = getattr(self, "_auto_refresh_task", None)
        if task is not None and not task.done():
            # the loop scans within a second and starts its countdown over
            self._toy_scan_now = True
            return
        try:
            asyncio.run_coroutine_threadsafe(self._async_start_scanning(), self.async_loop)
        except Exception as e:
            self.log_message(f"Scan for toys failed: {e}")

    # ------------------------------------------------------------------
    # Status snapshots + engine introspection (primitives only)
    # ------------------------------------------------------------------

    def get_connected_device_names(self) -> set:
        """Get set of currently connected device names"""
        if not self.haptic_engine:
            return set()
        return set(self.haptic_engine.list_connected_device_names())

    def get_connected_toys_in_order(self) -> List[str]:
        """The connected toys in the order they connected this launch: a
        newcomer goes after the ones already there, so no toy's place --
        its number and colour on Home, its number in the friends' Which
        toys -- moves when another connects (Blise's call, 2026-10-28;
        Home used to sort them by name). One that drops and comes back
        goes after the others."""
        now = (list(self.haptic_engine.list_connected_device_names())
               if self.haptic_engine else [])
        order = [n for n in getattr(self, "_toy_order", []) if n in now]
        order += [n for n in now if n not in order]
        self._toy_order = order
        return list(order)

    def get_device_motor_counts(self) -> dict:
        """Facade method to get motor counts safely from the hardware engine."""
        if not self.haptic_engine:
            return {}
        return self.haptic_engine.get_motor_count_map()

    def get_intiface_status(self) -> Dict[str, Any]:
        """Quick snapshot of the Buttplug/Intiface backend's state for
        the UI. It gets primitives only and
        never reaches into self.haptic_engine directly."""
        engine = getattr(self, "haptic_engine", None)
        connected = bool(engine and engine.is_connected)
        try:
            device_count = len(engine.list_connected_device_names()) if connected else 0
        except Exception:
            device_count = 0
        return {"connected": connected, "device_count": device_count}

    # ------------------------------------------------------------------
    # Linear actuator config sync
    # ------------------------------------------------------------------

    def update_linear_motor_config(self, device_name: str, motor_idx: int) -> None:
        """Facade: read the persisted linear settings for one motor and forward
        them to the HapticEngine. Phase 2 promoted the physics knobs
        (min_pos/max_pos/resting_pos/resting_time_s) to per-motor, so this
        forwards any that are stored alongside mode/idle."""
        if not self.haptic_engine:
            return
        kwargs: Dict[str, Any] = {
            "mode": self.mode_manager.get_profile_config(
                device_name, f"motor_{motor_idx}_linear_mode", "position"
            ),
            "idle": self.mode_manager.get_profile_config(
                device_name, f"motor_{motor_idx}_linear_idle", "rest"
            ),
        }
        for key in ("min_pos", "max_pos", "resting_pos", "resting_time_s"):
            raw = self.mode_manager.get_profile_config(
                device_name, f"motor_{motor_idx}_{key}", None
            )
            if raw is None:
                continue
            try:
                kwargs[key] = float(raw)
            except (TypeError, ValueError):
                continue
        self.haptic_engine.set_linear_config(device_name, motor_idx, **kwargs)

    def _sync_linear_configs(self, devices_dict: dict) -> set:
        """Push the persisted linear mode/idle setting for every motor on every
        freshly discovered device into the engine. Called once on `devices_found`
        so the engine starts with the right behavior even before the user touches
        the UI.

        Returns the set of device names whose persisted motor_kinds
        differed from what the engine just reported — that signal tells
        the queue handler to rebuild ONLY those device frames so motor
        cards pick up the new kinds (the cards bake the kind into
        their widget at construction time and don't track changes
        otherwise). Empty set means no rebuild needed.
        """
        changed_devices: set = set()
        for index, info in (devices_dict or {}).items():
            if isinstance(info, dict):
                device_name = info.get("name")
                motor_count = info.get("motor_count", 0)
            else:
                continue
            if not device_name:
                continue
            # Persist motor_count and motor_kinds so build_stored_devices_ui can
            # render the correct number of motor rows and linear controls even
            # when the device is offline. motor_count must be saved here (not just
            # in build_device_list_ui) because that path skips devices already in
            # device_ui_frames, leaving a stale count in the profile after the
            # first incomplete hot-plug detection (e.g. Lovense Gravity reporting
            # only its vibrate motor before BLE negotiation finishes).
            if motor_count > 0:
                self.mode_manager.update_device_config(device_name, "motor_count", motor_count)
            kinds = info.get("motor_kinds")
            if kinds is not None:
                # Only flag a device as changed when its entry already
                # had kinds and they differ — first-time-connect
                # populates from None and is handled by
                # build_device_list_ui's fresh-frame construction
                # path; no rebuild needed.
                existing = self.mode_manager.get_profile_config(
                    device_name, "motor_kinds", None
                )
                fresh = list(kinds)
                if existing is not None and existing != fresh:
                    changed_devices.add(device_name)
                self.mode_manager.update_device_config(
                    device_name, "motor_kinds", fresh
                )
            for motor_idx in range(motor_count):
                self.update_linear_motor_config(device_name, motor_idx)
        if changed_devices:
            # Re-run the seeder so every mode's feel layer gains mix blocks
            # for any motors that just appeared (e.g. a second motor
            # finishing BLE negotiation after an incomplete first report).
            self._seed_known_devices()
        return changed_devices

    # ------------------------------------------------------------------
    # Hot target dispatch + per-toy mutes
    # ------------------------------------------------------------------

    def update_device_target(self, device_name: str, value: float, motor_index: int):
        """Update target intensity for a specific device and motor

        Args:
            device_name: Name of the device
            value: New intensity value (0.0 to 1.0)
            motor_index: Motor index (-1 for all motors, 0+ for specific)
        """
        # Prevent programmatic UI changes from echoing back to the controller
        if getattr(self, '_is_updating_ui', False):
            return

        # Only send updates if connected
        if not self.haptic_engine or not self.haptic_engine.is_connected:
            return

        real_value = float(value)
        # Two ways the engine can be silenced for this motor:
        #   1. Per-toy session mute (Phase 1).
        #   2. Per-motor simulator suppression from the wrapper's
        #      Send-to-toy toggle (Cut 7). The router holds the
        #      suppression set; `should_send_to_toy` returns False
        #      while the wrapper has the toggle off mid-simulation.
        # Either forces the engine value to 0 while the meter keeps
        # showing the real mixer output.
        #
        # Note: `should_send_to_toy` is keyed by specific motor
        # indices. A `motor_index == -1` broadcast (only used at
        # construction time to zero all motors) bypasses the
        # suppression check because (device, -1) is never in the
        # set. That's fine because the simulator only suppresses
        # specific motors and -1 broadcasts already write 0.
        if (device_name in self._muted_devices
                or not self.motor_router.should_send_to_toy(
                    device_name, motor_index
                )):
            engine_value = 0.0
        elif self.get_master_scale() <= 0.0:
            # Off — the panic switch. The master scale is applied upstream
            # now (motor_router folds it into each chain's Output stage, so
            # a chain's minimum-output floor can sit downstream of it), but
            # silence must never wait for a recompute: zero it here too.
            engine_value = 0.0
            if self.is_ogp_test_active():
                # The OGP/Test floor still rides on top so the menu's
                # connectivity pulse works even in Off mode.
                engine_value = max(engine_value, self._test_floor(
                    device_name, motor_index))
        else:
            # Already carries the master scale (see above) and the chain's
            # Output band. The OGP/Test floor rides on top.
            engine_value = real_value
            if self.is_ogp_test_active():
                engine_value = max(engine_value, self._test_floor(
                    device_name, motor_index))

        # Send the command safely to the Haptic Engine
        self.haptic_engine.update_target(device_name, motor_index, engine_value)

        # Vibe meter shows the pre-mute value so the user can still see what
        # the mixer is producing while the toy is silent. The UI greys the
        # meter while the device is muted. It now reads post-strength and
        # post-Output-band — that value is the toy's, which is what a meter
        # sitting on the motor card should be showing.
        self.ui.update_motor_vibe(device_name, motor_index, real_value)

    def _test_floor(self, device_name: str, motor_index: int) -> float:
        """The OGP/Test pulse level for THIS motor, remapped into its
        calibrated output band.

        A fixed raw level stops meaning the same thing across a rig once
        motors are calibrated: on a motor whose band starts above the pulse
        level, a raw floor lands in the dead zone and the connectivity
        check reads as a dead toy. Never raises into dispatch — an
        unroutable motor falls back to the raw level, which is what the
        pulse did before bands existed."""
        level = self.get_ogp_test_level()
        try:
            return self.motor_router.map_into_output_band(
                device_name, motor_index, level)
        except Exception:
            return level

    def set_device_muted(self, device_name: str, muted: bool) -> None:
        """Soft-mute a single toy (or unmute). When muted, the engine target
        for every motor on this device is forced to 0; the router and mixer
        keep computing so meters still reflect what *would* be playing.

        Session-only — see `_muted_devices` for the rationale. The UI calls
        this from the per-toy mute toggle in the collapsed bar."""
        if muted:
            if device_name in self._muted_devices:
                return
            self._muted_devices.add(device_name)
            # Push 0 to every motor of this device right now rather than
            # waiting for the next router tick — keeps the "mute is a safety
            # toggle" promise honest.
            if self.haptic_engine and self.haptic_engine.is_connected:
                try:
                    counts = self.haptic_engine.get_motor_count_map() or {}
                except Exception:
                    counts = {}
                motor_count = int(counts.get(device_name, 1))
                for motor_idx in range(motor_count):
                    self.haptic_engine.update_target(device_name, motor_idx, 0.0)
        else:
            self._muted_devices.discard(device_name)
            # Next router tick will push the real value back to the engine;
            # no need to forcibly restore anything here.

    def is_device_muted(self, device_name: str) -> bool:
        return device_name in self._muted_devices

    def clear_all_device_mutes(self) -> None:
        """Drop all per-toy mutes. Called on profile switch so a previous
        profile's safety toggle doesn't silently follow the user into a new
        config."""
        if not self._muted_devices:
            return
        self._muted_devices.clear()

    # ------------------------------------------------------------------
    # Anti-stuck for the toys (antistuck.py): the toys' switch and timers
    # (the Toys page) and each toy's own on / off (its bar's chip)
    # ------------------------------------------------------------------

    def get_toys_antistuck(self) -> Dict[str, Any]:
        """The toys' `{enabled, active_s, peaked_s}`."""
        return self._get_toy_antistuck()

    def set_toys_antistuck(self, **changes) -> None:
        """Change the toys' anti-stuck (any of enabled / active_s /
        peaked_s); the router reads it on its next tick."""
        new = antistuck.changed(self.get_toys_antistuck(), **changes)
        for field, key in antistuck.TOY_KEYS.items():
            if field in changes and self.get_app_setting(key) != new[field]:
                self.set_app_setting(key, new[field])
        self._wake_routing()

    def is_toy_antistuck_on(self, device_name: str) -> bool:
        """A toy's own anti-stuck switch (on unless switched off)."""
        return antistuck.toy_on(self.mode_manager.wiring.get(device_name))

    def set_toy_antistuck(self, device_name: str, on: bool) -> None:
        """A toy's own anti-stuck on / off: a rig fact, shared by every mode
        and remembered (modes.json). Off only counts while the toys'
        anti-stuck is on; switching it off is asked again by Ctrl+Z
        (ModeManager.history_asks)."""
        if bool(on) == self.is_toy_antistuck_on(device_name):
            return
        self.mode_manager.update_device_config(device_name, antistuck.TOY_KEY, bool(on))
        self.mode_manager.save_profiles()
        self.log_message(f"{device_name}: anti-stuck "
                         + ("on" if on else "off -- a frozen contact keeps it playing"))
        self._wake_routing()

    # ------------------------------------------------------------------
    # Test pulses
    # ------------------------------------------------------------------

    def test_device(self, device_name: str) -> None:
        """Fire a short test pulse on every vibrate motor of `device_name`.

        Phase 1 spec: 0.3s at 0.5 intensity. Fire-and-forget so the UI never
        blocks. Linear motors are intentionally skipped (same rationale as
        Purr-Check)."""
        if not (self.async_loop and self.haptic_engine and self.haptic_engine.is_connected):
            return
        try:
            asyncio.run_coroutine_threadsafe(
                self.haptic_engine.async_test_device(
                    device_name, intensity=0.5, duration_s=0.3
                ),
                self.async_loop,
            )
        except Exception as e:
            self.log_message(f"test_device({device_name}) failed: {e}")

    def trigger_purr_check(self):
        """Home -> "Test all": pulse every connected toy's vibrate
        motors at a low level for ~1 s.

        Fire-and-forget, like test_device. The check sleeps a full second
        on the engine loop, so waiting for it here -- as this used to, for
        up to 3 s -- froze the whole window on every click. A failure is
        logged from the engine thread; log_message marshals to the GUI."""
        if not (self.async_loop and self.haptic_engine
                and self.haptic_engine.is_connected):
            self.log_message("Test all: no toys connected.")
            return
        try:
            future = asyncio.run_coroutine_threadsafe(
                self.haptic_engine.async_purr_check(), self.async_loop)
        except Exception as e:
            self.log_message(f"Purr-Check failed: {e}")
            return

        def _report(fut):
            if fut.cancelled():   # loop torn down mid-check; nothing to say
                return
            exc = fut.exception()
            if exc is not None:
                self.log_message(f"Purr-Check failed: {exc}")

        future.add_done_callback(_report)
