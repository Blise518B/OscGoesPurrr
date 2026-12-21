"""The DG-Lab Coyote facade mixin -- up to two Coyote 3.0 e-stim units over
Bluetooth, each channel driven by parameters on the avatar (Float or Bool).

Behind `feature_coyote`, off by default. The UI talks to the engine, the
router and the persisted settings only through these methods.

It is e-stim: the engine is the last gate (coyote_engine.py), and this
layer adds what only the app knows -- which Coyote the user picked for
which slot (the settings hold it; the engine is told, and connects to no
other), Feel it held back while output is Off, and Home's switch to Off
kept across restarts.

Assumes the host controller (OscGoesPurrrApp) has `self.thread_queue`,
`self.get_feature_enabled()`, `self.get_master_scale()` and
`self.log_message`. Owns `self.coyote_settings`, `self.coyote_engine` and
`self.coyote_router`.
"""

from typing import Any, Dict, List, Optional

from coyote_engine import CoyoteEngine
from coyote_limits import CHANNELS, SLOTS
from coyote_router import CoyoteRouter
from parameter_store import store
from settings.coyote import CoyoteSettingsManager

FEATURE_COYOTE = "feature_coyote"


class CoyoteFacade:
    """Mixin: Coyote-related controller methods. Composed into OscGoesPurrrApp."""

    # ------------------------------------------------------------------
    # Lifecycle -- main.py calls init in _setup_components, shutdown on quit
    # ------------------------------------------------------------------

    def _coyote_new_engine(self, **kw) -> CoyoteEngine:
        """The engine on the real radio (tests hand in a fake one)."""
        return CoyoteEngine(**kw)

    def _coyote_init(self) -> None:
        self.coyote_settings = CoyoteSettingsManager()
        self.coyote_engine = self._coyote_new_engine(
            log=lambda m: self.thread_queue.put(("ui_update", m)))
        if not self.coyote_settings.get_enabled():
            self.coyote_engine.set_paused(True)       # switched off last time
        self.coyote_router = CoyoteRouter(
            self.coyote_engine,
            get_slots=self.coyote_settings.get_slots,
            get_master_scale=self.get_master_scale,
            get_antistuck=self.coyote_settings.get_antistuck)
        self._coyote_apply()

        def state_changed() -> None:
            # engine threads: the router ticks at the new pace now; the UI
            # and the "connected" parameters hear it on the main thread
            self.coyote_router.wake()
            self.thread_queue.put(("coyote_state", None))
        self.coyote_engine.set_state_callback(state_changed)
        if self.get_feature_enabled(FEATURE_COYOTE):
            self._coyote_start()

    def _coyote_apply(self) -> None:
        """Settings -> engine and router (startup, and after every change)."""
        self.coyote_engine.configure(self.coyote_settings.get_slots())
        self.coyote_router.configure()

    def _coyote_start(self) -> None:
        self.coyote_engine.start(self.coyote_settings.get_auto_connect())
        self.coyote_router.start()

    def _coyote_shutdown(self) -> None:
        """Quit: every Coyote's strength to 0, then let go (the engine's
        stop)."""
        router = getattr(self, "coyote_router", None)
        if router is not None:
            router.stop()
        eng = getattr(self, "coyote_engine", None)
        if eng is not None:
            eng.stop()

    def _coyote_feature_changed(self, enabled: bool) -> None:
        if enabled:
            self._coyote_start()
        else:
            self.coyote_router.stop()
            self.coyote_engine.stop()
            self.log_message("Coyote off — strength set to 0, Bluetooth let go")

    def _coyote_on_osc(self, address: str) -> None:
        """OSC receive thread: wake the router for one of its contacts."""
        router = getattr(self, "coyote_router", None)
        if router is not None:
            router.notify(address)

    # ------------------------------------------------------------------
    # UI-facing API
    # ------------------------------------------------------------------

    def get_coyote_status(self) -> Dict[str, Any]:
        """`slots` holds each slot's settings and what its device says;
        `found` is every Coyote of the last scan that no slot holds --
        `{address, name, rssi}` -- for the page to offer. In address order,
        whatever the signal does: a row never moves under the pointer
        between two looks."""
        s = self.coyote_settings
        snap = self.coyote_engine.status_snapshot()
        saved = s.get_slots()
        slots = []
        for i in range(SLOTS):
            eng = snap["slots"][i]
            channels = {}
            for c in CHANNELS:
                ch = dict(saved[i]["channels"][c])
                ch.update(strength=eng["channels"][c]["strength"],
                          want=eng["channels"][c]["want"],
                          zeroing=eng["channels"][c]["zeroing"])
                channels[c] = ch
            slots.append({"slot": i, "address": saved[i]["address"],
                          "name": eng["name"], "connected": eng["connected"],
                          "battery": eng["battery"], "feedback": eng["feedback"],
                          "channels": channels})
        held = {x["address"] for x in saved if x["address"]}
        return {
            "feature": self.get_feature_enabled(FEATURE_COYOTE),
            "available": snap["available"],
            "connected": any(x["connected"] for x in slots),
            "wanted": snap["wanted"],
            "paused": snap["paused"],
            "scanning": snap["scanning"],
            "last_error": snap["error"],
            "auto_connect": s.get_auto_connect(),
            "antistuck": s.get_antistuck(),
            "slots": slots,
            "found": sorted(({"address": d["address"], "name": d["name"],
                              "rssi": d["rssi"]}
                             for d in snap["seen"] if d["address"] not in held),
                            key=lambda d: d["address"]),
            "output_off": bool(self.get_master_scale() <= 0.0),
        }

    def set_coyote_auto_connect(self, enabled: bool) -> None:
        self.coyote_settings.set_auto_connect(bool(enabled))

    def set_coyote_channel(self, slot: int, channel: str, changes: Dict[str, Any]) -> None:
        """Change a channel's settings (on or off, its limit, pulses per
        second, rise time, balance); a partial dict changes only those. A
        new limit or balance is written to the device before its next
        frame. Its parameters have their own methods, below."""
        changes = {k: v for k, v in (changes or {}).items() if k != "sources"}
        self.coyote_settings.set_channel(slot, channel, changes)
        self._coyote_apply()

    # ---- the parameters that play a channel ----

    @staticmethod
    def _coyote_kind_of(value: Any) -> str:
        """What a parameter's live value says it is: True / False a Bool,
        anything else a Float."""
        return "bool" if isinstance(value, bool) else "float"

    def coyote_add_source(self, slot: int, channel: str, parameter: str = "") -> str:
        """A parameter more for a channel, switched on. A name the avatar
        sends right now takes the kind of its value (a Bool for True /
        False). Its id, or "" when the channel already has the most."""
        from utilities import strip_param_prefix
        bare = strip_param_prefix(parameter or "")
        kind = "float"
        if bare:
            kind = self._coyote_kind_of(store.get_values((bare,)).get(bare))
        sid = self.coyote_settings.add_source(slot, channel, bare, kind)
        self._coyote_apply()
        return sid

    def set_coyote_source(self, slot: int, channel: str, source_id: str,
                          changes: Dict[str, Any], guess_kind: bool = False) -> None:
        """Change one parameter's settings: its name, Float or Bool, and
        what each kind has (Starts at, Sensitivity; Intensity, While on or
        Pulse, Pulse length). With `guess_kind`, a new name the avatar sends
        right now also sets the kind from its value (Pick…)."""
        changes = dict(changes or {})
        if guess_kind and changes.get("parameter"):
            from utilities import strip_param_prefix
            bare = strip_param_prefix(changes["parameter"])
            value = store.get_values((bare,)).get(bare)
            if value is not None:
                changes["kind"] = self._coyote_kind_of(value)
        self.coyote_settings.set_source(slot, channel, source_id, changes)
        self._coyote_apply()

    def coyote_remove_source(self, slot: int, channel: str, source_id: str) -> None:
        self.coyote_settings.remove_source(slot, channel, source_id)
        self._coyote_apply()

    def get_coyote_antistuck(self) -> Dict[str, Any]:
        """The Coyotes' own anti-stuck: `{enabled, active_s, peaked_s}`."""
        return self.coyote_settings.get_antistuck()

    def set_coyote_antistuck(self, **changes) -> None:
        """Change the Coyotes' anti-stuck; the router reads it every tick."""
        self.coyote_settings.set_antistuck(**changes)
        self.coyote_router.wake()

    def get_coyote_live(self) -> List[Dict[str, Dict[str, Any]]]:
        """Per slot and channel, for the page's meters: the strongest
        parameter's level (`strength`, 0..1, before the sidebar's
        strength), the level asked for, the pulse intensity going out
        (0-100), whether the test is playing, and each parameter's own
        {value, level} by its id."""
        routed = self.coyote_router.live()
        out = self.coyote_engine.live()
        return [{c: {"strength": routed[i][c]["strength"],
                     "level": routed[i][c]["level"],
                     "sources": routed[i][c].get("sources", {}),
                     "out": out[i][c]["out"],
                     "testing": out[i][c]["testing"]} for c in CHANNELS}
                for i in range(SLOTS)]

    def get_coyote_sources_found(self, slot: int, channel: str) -> Dict[str, Optional[bool]]:
        """Whether the worn avatar has each of a channel's parameters, by
        id: True / False, or None for one with no name yet and while there's
        nothing to check against (VRChat's list of the avatar's parameters,
        plus what it has sent). One look at the avatar for all of them."""
        sources = self.coyote_settings.get_channel(slot, channel)["sources"]
        names = self._coyote_avatar_names() if any(s["parameter"] for s in sources) else None
        return {s["id"]: (None if names is None or not s["parameter"]
                          else s["parameter"] in names) for s in sources}

    def _coyote_avatar_names(self):
        import vrchat_avatars
        params = store.get_all_parameters() or {}
        get_id = getattr(self, "get_current_avatar_id", None)
        listed = vrchat_avatars.avatar_parameters(get_id()) if get_id is not None else None
        if listed is None and not params:
            return None
        return set(params) | set(listed or ())

    # ---- the devices ----

    def coyote_connect_now(self) -> None:
        """Look for Coyotes now: the slots' own are connected, any other is
        listed under `found` for the user to pick. Returns at once; the scan
        runs on the engine's own thread."""
        self._coyote_apply()
        self.coyote_engine.connect()

    def coyote_use(self, address: str, slot: int) -> bool:
        """Put a found Coyote in a slot: the one way a Coyote gets one. It
        is remembered there and connected (its strength set to 0 first, the
        slot's limit written to it). Only an address the last scan saw is
        taken, so nothing typed or stale lands in a slot."""
        address = address.strip() if isinstance(address, str) else ""
        seen = {d["address"] for d in self.coyote_engine.status_snapshot()["seen"]}
        if not address or address not in seen or not 0 <= slot < SLOTS:
            return False
        self.coyote_settings.set_address(slot, address)
        self._coyote_apply()
        self.coyote_engine.connect()
        self.log_message(f"Coyote {slot + 1}: {address} — its strength starts at 0")
        return True

    def coyote_disconnect(self) -> None:
        """Let go of every Coyote (strength to 0 first) until Connect is
        pressed again -- so the DG-Lab app can have them."""
        self.coyote_engine.release()
        self.log_message("Coyote: let go — press Connect to take them again")

    def coyote_forget(self, slot: int) -> None:
        """Empty a slot: its Coyote is let go (strength to 0 first) and no
        longer looked for. The slot's channel settings stay."""
        self.coyote_settings.set_address(slot, "")
        self._coyote_apply()

    def coyote_swap_slots(self) -> None:
        """The two Coyotes trade slots (and with them, channel settings and
        contacts). Both are let go and found again in their new slots."""
        self.coyote_settings.swap_slots()
        self._coyote_apply()
        if self.coyote_engine.status_snapshot().get("wanted"):
            self.coyote_engine.connect()

    def coyote_set_strength(self, slot: int, channel: str, value) -> bool:
        """Ask a Coyote for a channel strength (0..its limit), as turning
        its wheel would. Going up climbs step by step."""
        return self.coyote_engine.set_strength(slot, channel, value)

    def coyote_feel(self, slot: int, channel: str, on: bool) -> bool:
        """Feel it: play a channel at full intensity, at the strength its
        wheel is set to, until switched off (ten seconds at most). The way
        to set the wheel. Held back while output is Off or the Coyotes are
        stopped; output going Off ends it (the router)."""
        if on and self.get_master_scale() <= 0.0:
            self.log_message("Coyote test held back: output is Off.")
            return False
        ok = self.coyote_engine.test(slot, channel, bool(on))
        if on and not ok:
            self.log_message("Coyote test held back: stopped, or not connected.")
        return ok

    def coyote_stop_all(self) -> None:
        """Stop, and Home's switch to Off: every channel silent and its
        strength back to 0 now, and held there -- across restarts too --
        until it is switched on."""
        self.coyote_engine.set_paused(True)
        self.coyote_settings.set_enabled(False)
        self.log_message("Coyote stopped — strength set to 0; switch it on and "
                         "turn the strength up to feel it again")

    def coyote_resume(self) -> None:
        self.coyote_engine.set_paused(False)
        self.coyote_settings.set_enabled(True)
        self.log_message("Coyote on (strength starts at 0)")
