"""DG-Lab Coyote 3.0 state: up to two of them (coyote_limits.SLOTS), each a
slot that remembers its device by Bluetooth address, with two channels (A
and B). A channel holds what is written to the device -- its soft strength
limit and the two balance values, which the Coyote keeps across power
cycles -- how it plays (pulses per second, rise time), and the avatar
parameters that play it (`sources`, up to coyote_limits.MAX_SOURCES, the
strongest wins). Each is a raw avatar parameter, as for the PSVR2
(psvr2_router says why), and either a Float (Starts at, Sensitivity) or a
Bool (Intensity, While on or a Pulse of Pulse length) -- Blise's ask,
2026-12-21. Each carries an `id`, so Ctrl+Z follows one through a removal.
A channel from before then had one Float parameter of its own
(`parameter`, `threshold`, `gain`); it is read as a list of that one.

It is e-stim, so auto-connect starts off: the Coyotes are joined when
Connect is pressed (the shockers and OWO wait to be asked too), and a slot
only ever holds a Coyote the user put there -- the engine connects to a
slot's address and no other. Every value is kept inside coyote_limits'
table; the engine clamps again.

The full edition's `coyote_settings.json` shares this folder and the file
name. Its keys (`address`, `limit_a`, `channels` ...) are left as they are;
this edition's live under `slots`."""

from typing import Any, Dict, List

import antistuck
import coyote_limits as limits
from coyote_limits import CHANNELS, SLOTS
from utilities import strip_param_prefix

from ._base import JsonSettingsManager
from ._paths import COYOTE_SETTINGS_FILE

#: A channel's keys that are numbers out of coyote_limits.RANGES.
_NUMBERS = ("limit", "hz", "rise_s", "frequency_balance", "intensity_balance")
#: A parameter's: a Float's shaping and a Bool's. Both are kept whichever
#: it is, so switching back finds the values as they were.
_SOURCE_NUMBERS = ("threshold", "gain", "level", "burst_s")


def _default_channel() -> Dict[str, Any]:
    out: Dict[str, Any] = {k: limits.default(k) for k in _NUMBERS}
    out.update({"enabled": False, "sources": []})
    return out


def _new_id(taken) -> str:
    i = 1
    while f"p{i}" in taken:
        i += 1
    return f"p{i}"


def clean_source(cfg: Any, taken=()) -> Dict[str, Any]:
    """One parameter that plays a channel, every value inside its range;
    its id kept if it is one and not `taken`, else a new one."""
    cfg = cfg if isinstance(cfg, dict) else {}
    out: Dict[str, Any] = {k: limits.clean(k, cfg.get(k)) for k in _SOURCE_NUMBERS}
    kind = cfg.get("kind")
    out["kind"] = kind if kind in limits.KINDS else "float"
    mode = cfg.get("mode")
    out["mode"] = mode if mode in limits.BOOL_MODES else "hold"
    param = cfg.get("parameter")
    # strip_param_prefix so a full "/avatar/parameters/X" path (a
    # hand-edited file, or pasted out of the OSC Inspector) matches the
    # bare parameter_store keys the router looks up.
    out["parameter"] = strip_param_prefix(param) if isinstance(param, str) else ""
    sid = cfg.get("id")
    out["id"] = sid if isinstance(sid, str) and sid and sid not in taken else _new_id(taken)
    return out


def clean_sources(value: Any) -> List[Dict[str, Any]]:
    value = value if isinstance(value, list) else []
    out: List[Dict[str, Any]] = []
    for cfg in value[:limits.MAX_SOURCES]:
        out.append(clean_source(cfg, {s["id"] for s in out}))
    return out


def _default_slot() -> Dict[str, Any]:
    return {"address": "", "channels": {c: _default_channel() for c in CHANNELS}}


def clean_channel(cfg: Any) -> Dict[str, Any]:
    base = _default_channel()
    if not isinstance(cfg, dict):
        return base
    out = {k: limits.clean(k, cfg.get(k, base[k])) for k in _NUMBERS}
    out["enabled"] = cfg.get("enabled") is True
    sources = cfg.get("sources")
    if not isinstance(sources, list):
        # before 2026-12-21 a channel had one Float parameter of its own
        old = cfg.get("parameter")
        old = strip_param_prefix(old) if isinstance(old, str) else ""
        sources = ([{"parameter": old, "kind": "float", "threshold": cfg.get("threshold"),
                     "gain": cfg.get("gain")}] if old else [])
    out["sources"] = clean_sources(sources)
    return out


def clean_slot(cfg: Any) -> Dict[str, Any]:
    cfg = cfg if isinstance(cfg, dict) else {}
    chans = cfg.get("channels") if isinstance(cfg.get("channels"), dict) else {}
    address = cfg.get("address")
    return {"address": address.strip() if isinstance(address, str) else "",
            "channels": {c: clean_channel(chans.get(c)) for c in CHANNELS}}


def clean_slots(value: Any) -> List[Dict[str, Any]]:
    """Exactly SLOTS slots, whatever the file holds. One address is in one
    slot only: a second slot naming it is emptied."""
    value = value if isinstance(value, list) else []
    slots = [clean_slot(value[i] if i < len(value) else None) for i in range(SLOTS)]
    taken = set()
    for slot in slots:
        if slot["address"] and slot["address"] in taken:
            slot["address"] = ""
        taken.add(slot["address"])
    return slots


class CoyoteSettingsManager(JsonSettingsManager):
    HISTORY_KEY = "coyote"
    HISTORY_LABEL = "Coyote"

    @staticmethod
    def history_asks(current: Dict[str, Any], target: Dict[str, Any]) -> list:
        """Ctrl+Z (settings_history.py): an undo or redo that switches the
        Coyotes back on after Stop, raises a channel's strength limit,
        puts a Coyote (back) in a slot or loosens the anti-stuck asks first
        -- as doing it by hand would."""
        from settings_history import Ask, turned_on
        asks = []
        if turned_on(current, target, ("enabled",), True):
            asks.append(Ask("confirm", "switches the Coyotes on again"))
        now, then = clean_slots((current or {}).get("slots")), clean_slots((target or {}).get("slots"))
        for i in range(SLOTS):
            for c in CHANNELS:
                a, b = now[i]["channels"][c]["limit"], then[i]["channels"][c]["limit"]
                if b > a:
                    asks.append(Ask("confirm", f"raises Coyote {i + 1} channel {c}'s "
                                    f"strength limit to {b}"))
            if then[i]["address"] and then[i]["address"] != now[i]["address"]:
                asks.append(Ask("confirm", f"connects Coyote {i + 1} to "
                                f"{then[i]['address']} again"))
        for what in antistuck.loosens((current or {}).get("antistuck"),
                                      (target or {}).get("antistuck")):
            asks.append(Ask("confirm", f"Coyote anti-stuck: {what}"))
        return asks

    FILE_PATH = COYOTE_SETTINGS_FILE

    DEFAULTS: Dict[str, Any] = {
        "auto_connect": False,
        # Home's On / Off: off holds every channel silent and its strength
        # at 0, still connected, until switched on again -- across restarts.
        "enabled": True,
        # Its own anti-stuck (antistuck.py), from the start.
        "antistuck": dict(antistuck.DEFAULTS),
        "slots": [_default_slot() for _ in range(SLOTS)],
    }

    def _post_load(self, loaded: Dict[str, Any]) -> None:
        self.settings["antistuck"] = antistuck.clean(self.settings.get("antistuck"))
        self.settings["slots"] = clean_slots(self.settings.get("slots"))

    # ---- connection ----
    def get_auto_connect(self) -> bool:
        return self.settings.get("auto_connect") is True

    def set_auto_connect(self, value: bool) -> None:
        self.settings["auto_connect"] = bool(value)
        self._save()

    # ---- On / Off ----
    def get_enabled(self) -> bool:
        return bool(self.settings.get("enabled", True))

    def set_enabled(self, value: bool) -> None:
        self.settings["enabled"] = bool(value)
        self._save()

    # ---- anti-stuck (antistuck.py) ----
    def get_antistuck(self) -> Dict[str, Any]:
        """`{enabled, active_s, peaked_s}`, what the router reads."""
        return antistuck.clean(self.settings.get("antistuck"))

    def set_antistuck(self, **changes) -> None:
        new = antistuck.changed(self.get_antistuck(), **changes)
        if new != self.get_antistuck():
            self.settings["antistuck"] = new
            self._save()

    # ---- slots ----
    def get_slots(self) -> List[Dict[str, Any]]:
        """Every slot, cleaned: what the engine and the router read."""
        return clean_slots(self.settings.get("slots"))

    def get_address(self, slot: int) -> str:
        slots = self.get_slots()
        return slots[slot]["address"] if 0 <= slot < SLOTS else ""

    def set_address(self, slot: int, address: str) -> None:
        """Which Coyote a slot holds ("" = none) -- the one the user picked
        for it. The address leaves any other slot that had it."""
        if not 0 <= slot < SLOTS:
            return
        address = address.strip() if isinstance(address, str) else ""
        slots = self.get_slots()
        if slots[slot]["address"] == address:
            return
        for other in slots:
            if address and other["address"] == address:
                other["address"] = ""
        slots[slot]["address"] = address
        self.settings["slots"] = slots
        self._save()

    def swap_slots(self) -> None:
        """The two Coyotes trade places: the addresses move, each slot's
        channel settings stay with the slot."""
        slots = self.get_slots()
        if SLOTS < 2 or slots[0]["address"] == slots[1]["address"]:
            return
        slots[0]["address"], slots[1]["address"] = slots[1]["address"], slots[0]["address"]
        self.settings["slots"] = slots
        self._save()

    def get_channel(self, slot: int, channel: str) -> Dict[str, Any]:
        if not 0 <= slot < SLOTS or channel not in CHANNELS:
            return _default_channel()
        return self.get_slots()[slot]["channels"][channel]

    # ---- the parameters that play a channel ----
    def _channel_of(self, slots, slot: int, channel: str):
        if not 0 <= slot < SLOTS or channel not in CHANNELS:
            return None
        return slots[slot]["channels"][channel]

    def add_source(self, slot: int, channel: str, parameter: str = "",
                   kind: str = "float") -> str:
        """A parameter more for a channel (and the channel switched on, so
        it plays). Its id, or "" when the channel has MAX_SOURCES already."""
        slots = self.get_slots()
        ch = self._channel_of(slots, slot, channel)
        if ch is None or len(ch["sources"]) >= limits.MAX_SOURCES:
            return ""
        src = clean_source({"parameter": parameter, "kind": kind},
                           {s["id"] for s in ch["sources"]})
        ch["sources"].append(src)
        ch["enabled"] = True
        self.settings["slots"] = slots
        self._save()
        return src["id"]

    def set_source(self, slot: int, channel: str, source_id: str,
                   changes: Dict[str, Any]) -> None:
        """Change only the given keys of one of a channel's parameters."""
        if not isinstance(changes, dict):
            return
        slots = self.get_slots()
        ch = self._channel_of(slots, slot, channel)
        if ch is None:
            return
        for i, src in enumerate(ch["sources"]):
            if src["id"] == source_id:
                merged = dict(src)
                merged.update({k: v for k, v in changes.items() if k in merged and k != "id"})
                new = clean_source(merged, {s["id"] for s in ch["sources"] if s is not src})
                if new == src:
                    return
                ch["sources"][i] = new
                self.settings["slots"] = slots
                self._save()
                return

    def remove_source(self, slot: int, channel: str, source_id: str) -> None:
        slots = self.get_slots()
        ch = self._channel_of(slots, slot, channel)
        if ch is None:
            return
        kept = [s for s in ch["sources"] if s["id"] != source_id]
        if len(kept) != len(ch["sources"]):
            ch["sources"] = kept
            self.settings["slots"] = slots
            self._save()

    def set_channel(self, slot: int, channel: str, changes: Dict[str, Any]) -> None:
        """Change only the given keys of one channel."""
        if not 0 <= slot < SLOTS or channel not in CHANNELS or not isinstance(changes, dict):
            return
        slots = self.get_slots()
        merged = dict(slots[slot]["channels"][channel])
        merged.update({k: v for k, v in changes.items() if k in merged})
        new = clean_channel(merged)
        if new == slots[slot]["channels"][channel]:
            return
        slots[slot]["channels"][channel] = new
        self.settings["slots"] = slots
        self._save()
