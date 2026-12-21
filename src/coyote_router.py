# coyote_router.py
# Maps avatar parameters onto the Coyotes' channels: each slot's A and B
# follow up to coyote_limits.MAX_SOURCES parameters each, so two Coyotes are
# four routed levels.
#
# A source is a **raw avatar parameter** picked straight off the avatar
# (the page lists the live parameters), as for the PSVR2 headset --
# psvr2_router says why -- and one of two kinds (Blise's ask, 2026-12-21):
#   * Float: a contact's closeness, a PhysBone's stretch, a radial. Past
#     its Starts at (threshold), times its Sensitivity (gain);
#   * Bool: touched or not, a toggle. On, it plays its Intensity (level %),
#     either for as long as it is on ("hold") or as a Pulse of `burst_s`
#     each time it comes on ("burst").
# A channel's level is its strongest source's (max): how much of the
# strength the device is set to plays. The router never touches that
# strength; it is the wheel's (coyote_engine).
#
# The rules every backend of this edition keeps:
#   * each slot's two levels go to the engine EVERY tick (zeros too): the
#     engine plays nothing it isn't sent again (coyote_limits.LEVEL_TTL_S),
#     so if this thread dies the channels go quiet;
#   * Off (strength 0, or held off while away) and VRChat going quiet
#     (StaleSignalMonitor, 10 s) send 0. Off also ends Feel it, which the
#     engine plays by itself: the moment Off begins, engine.end_all() --
#     Off's own edge, so it works with VRChat closed too (then "quiet" is
#     already true, and Feel it is how the strength gets set);
#   * a stuck parameter gets the toys' rule with the Coyotes' own switch
#     and timers (antistuck.py, on the Coyote page): a value between 0 and 1
#     that sits exactly still for `active_s` is cut (a real contact always
#     jitters), one at the top -- a Bool held on, too -- fades after
#     `peaked_s`; a new value brings it back. Each source has its own clock;
#     a Pulse ends by itself;
#   * never the VR menu's OGP/Test floor: that pulse is for motors. It is
#     e-stim -- Feel it on the page is the only test, and it is asked for.
#
# Latency: the thread polls at ~60 Hz, and the controller wakes it the
# moment one of its contacts arrives (notify(), on the OSC receive thread).
# set_levels only stores two numbers; the engine's own 100 ms beat -- the
# device's protocol -- carries the newest ones.

import math
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from coyote_limits import CHANNELS, SLOTS
from parameter_store import ParameterStore, store
from zone_strength import truthy
from polling import PollingThread
from psvr2_router import contact_strength
from router_base import StaleSignalMonitor
from suits_router import STUCK_EPSILON, stuck_factor
from utilities import strip_param_prefix

POLL_S = 1.0 / 60.0
IDLE_POLL_S = 0.5        # while no Coyote is connected
# The pulse intensity is a whole per cent, so a finer level changes nothing.
LEVEL_STEP = 0.01


def _seconds(value: Any, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return max(0.0, min(600.0, v)) if math.isfinite(v) else default


def _finite(value: Any, default: float = 0.0) -> float:
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return f if math.isfinite(f) else default


def shape_float(src: Dict[str, Any], strength01: float) -> float:
    """A Float source's 0..1 value, past its threshold and times its gain,
    as 0..1. Anything unreadable is 0. Pure."""
    nan = float("nan")
    v = _finite(strength01, nan)
    threshold = _finite(src.get("threshold", 0.0), nan)
    gain = _finite(src.get("gain", 1.0), nan)
    if not (v > threshold) or not gain > 0:       # also NaN: unreadable is 0
        return 0.0
    return max(0.0, min(1.0, (v - threshold) * gain))


def bool_level(src: Dict[str, Any]) -> float:
    """What a Bool source plays while it is on: its Intensity, 0..1. Pure."""
    return max(0.0, min(1.0, _finite(src.get("level", 100)) / 100.0))


def scaled(level01: float, scale: float) -> float:
    """A channel's level times the sidebar's strength (0 while Off),
    quantized to LEVEL_STEP. Pure."""
    s = _finite(scale)
    v = _finite(level01)
    if not s > 0 or not v > 0:
        return 0.0
    shaped = max(0.0, min(1.0, v * min(1.0, s)))
    return round(round(shaped / LEVEL_STEP) * LEVEL_STEP, 4)


def compute_level(src: Dict[str, Any], strength01: float, scale: float = 1.0) -> float:
    """One Float source on its own: shaped, then scaled. Pure."""
    return scaled(shape_float(src or {}, strength01), scale)


class CoyoteRouter(PollingThread):

    def __init__(self, engine,
                 get_slots: Callable[[], List[Dict[str, Any]]],
                 get_master_scale: Callable[[], float],
                 get_antistuck: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
                 clock: Callable[[], float] = time.monotonic,
                 poll_s: float = POLL_S,
                 param_store: Optional[ParameterStore] = None):
        super().__init__("CoyoteRouter")
        self.engine = engine
        self._get_slots = get_slots
        self._get_scale = get_master_scale
        # The Coyotes' own anti-stuck {enabled, active_s, peaked_s}
        # (antistuck.py; None = never cut).
        self._get_antistuck = get_antistuck or (lambda: None)
        self._clock = clock
        self._poll_s = poll_s
        self._store = param_store or store
        self._wake = threading.Event()
        self._stale = StaleSignalMonitor()
        self._keys: frozenset = frozenset()          # the parameters' canonical names
        # per source, keyed (slot, channel, source id)
        self._still: Dict[Tuple[int, str, str], Tuple[float, float]] = {}   # (value, since)
        self._was_on: Dict[Tuple[int, str, str], bool] = {}                 # a Bool's last
        self._pulse_until: Dict[Tuple[int, str, str], float] = {}           # a Pulse's end
        self._was_off = False
        self._live: List[Dict[str, Dict[str, float]]] = self._nothing()

    @staticmethod
    def _nothing() -> List[Dict[str, Dict[str, Any]]]:
        return [{c: {"strength": 0.0, "level": 0.0, "sources": {}} for c in CHANNELS}
                for _ in range(SLOTS)]

    @staticmethod
    def _sources(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
        sources = cfg.get("sources") if isinstance(cfg, dict) else None
        return [s for s in (sources or []) if isinstance(s, dict)]

    # ---- controller-facing --------------------------------------------
    def configure(self) -> None:
        """A parameter changed (GUI thread): follow the new names."""
        keys = set()
        for slot in self._get_slots() or []:
            for cfg in (slot.get("channels") or {}).values():
                for src in self._sources(cfg):
                    name = strip_param_prefix(src.get("parameter", ""))
                    if name:
                        keys.add(ParameterStore._canon_param_key(name))
        self._keys = frozenset(keys)
        self._wake.set()

    def notify(self, address: str) -> None:
        """OSC receive thread: wake the tick now if this is one of the
        contacts."""
        keys = self._keys
        if keys and ParameterStore._canon_param_key(strip_param_prefix(address)) in keys:
            self._wake.set()

    def wake(self) -> None:
        """A Coyote came or went (any thread): tick now, at the new pace."""
        self._wake.set()

    def live(self) -> List[Dict[str, Dict[str, Any]]]:
        """Per slot and channel, for the page: `strength`, the strongest
        source's level before the sidebar's strength; `level`, what is
        sent; `sources`, each source's own {value (what came in, after
        anti-stuck, 0..1), level (what it asks for, 0..1)} by its id."""
        return [{c: dict(v, sources={k: dict(s) for k, s in v["sources"].items()})
                 for c, v in slot.items()} for slot in self._live]

    def stop(self) -> None:
        super().stop()
        self._wake.set()

    # ---- loop ---------------------------------------------------------
    def _run(self) -> None:
        while not self._stop.is_set():
            # nothing connected: nothing to send, so look twice a second
            self._wake.wait(self._poll_s if self.engine.is_connected else IDLE_POLL_S)
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001
                print(f"[Coyote][Router] tick error: {e}")

    def _forget(self, key: Tuple[int, str, str]) -> None:
        self._still.pop(key, None)
        self._was_on.pop(key, None)
        self._pulse_until.pop(key, None)

    def _source_level(self, key: Tuple[int, str, str], src: Dict[str, Any],
                      params: Dict[str, Any], now: float,
                      stuck_cfg: Dict[str, Any]) -> Tuple[float, float]:
        """(the value that came in after anti-stuck, 0..1; what the source
        asks for, 0..1) for one source this tick."""
        name = str(src.get("parameter") or "").strip()
        if not name:
            self._forget(key)
            return 0.0, 0.0
        if src.get("kind") == "bool":
            on = truthy(params.get(name))
            # first seen (just added, a Coyote just connected): already on
            # is no touch -- e-stim never starts by surprise
            was = self._was_on.get(key, on)
            self._was_on[key] = on
            if src.get("mode") == "burst":
                self._still.pop(key, None)
                if on and not was:      # it came on: a Pulse, from now
                    self._pulse_until[key] = now + _finite(src.get("burst_s", 1.0), 1.0)
                playing = now < self._pulse_until.get(key, -1.0)
                return (1.0 if on else 0.0), (bool_level(src) if playing else 0.0)
            self._pulse_until.pop(key, None)
            value = self._unstick(key, 1.0 if on else 0.0, now, stuck_cfg)
            return value, bool_level(src) * value
        self._was_on.pop(key, None)
        self._pulse_until.pop(key, None)
        value = self._unstick(key, contact_strength(name, params), now, stuck_cfg)
        return value, shape_float(src, value)

    def _unstick(self, key: Tuple[int, str, str], strength: float, now: float,
                 cfg: Dict[str, Any]) -> float:
        """Anti-stuck's rule on one source: compared against what came in,
        never what went out, so a cut parameter stays cut until VRChat
        sends a new value."""
        if strength <= STUCK_EPSILON:
            self._still.pop(key, None)       # off: nothing held, timer forgotten
            return strength
        enabled = bool(cfg.get("enabled"))
        last = self._still.get(key)
        if last is None or abs(strength - last[0]) > STUCK_EPSILON or not enabled:
            last = (strength, now)           # moved (or switched off): the fuse restarts
        self._still[key] = last
        if not enabled:
            return strength
        return strength * stuck_factor(strength, max(0.0, now - last[1]),
                                       _seconds(cfg.get("active_s", 1.0), 1.0),
                                       _seconds(cfg.get("peaked_s", 10.0), 10.0))

    def tick(self) -> None:
        if not self.engine.is_connected:
            self._still.clear()
            self._was_on.clear()
            self._pulse_until.clear()
            self._live = self._nothing()
            return
        slots = self._get_slots() or []
        try:
            scale = float(self._get_scale())
        except Exception:  # noqa: BLE001
            scale = 0.0
        if not math.isfinite(scale):
            scale = 0.0
        off = scale <= 0.0
        if off and not self._was_off:
            # Off, just now: Feel it ends with the contacts, and the silent
            # frame goes out at once
            self.engine.end_all()
        self._was_off = off
        quiet = off or self._stale.is_stale()
        try:
            stuck_cfg = self._get_antistuck() or {}
        except Exception:  # noqa: BLE001
            stuck_cfg = {}
        if quiet:
            # nothing held, no Pulse waiting: a Bool still on when VRChat
            # comes back is no new touch
            self._still.clear()
            self._pulse_until.clear()
        names = []
        if not quiet:
            for slot in slots:
                for cfg in (slot.get("channels") or {}).values():
                    if cfg.get("enabled") is True:
                        for src in self._sources(cfg):
                            name = str(src.get("parameter") or "").strip()
                            if name:
                                names.append(name)
        params = self._store.get_values(tuple(names)) if names else {}
        now = self._clock()
        live = self._nothing()
        alive = set()
        for i in range(SLOTS):
            chans = (slots[i].get("channels") or {}) if i < len(slots) else {}
            levels = {}
            for c in CHANNELS:
                cfg = chans.get(c) or {}
                best = 0.0
                per: Dict[str, Dict[str, float]] = {}
                if not quiet and cfg.get("enabled") is True:
                    for src in self._sources(cfg):
                        key = (i, c, str(src.get("id") or ""))
                        alive.add(key)
                        value, asked = self._source_level(key, src, params, now, stuck_cfg)
                        per[key[2]] = {"value": value, "level": asked}
                        best = max(best, asked)       # the strongest wins
                level = scaled(best, scale)
                levels[c] = level
                live[i][c] = {"strength": best, "level": level, "sources": per}
            # every tick, zeros too: the engine plays nothing not sent again
            self.engine.set_levels(i, levels["A"], levels["B"])
        if not quiet:
            # a source removed or its channel switched off. Not while quiet:
            # a Bool's last value is kept, so one still on when VRChat (or
            # output) comes back is no new touch, and starts no Pulse
            for key in [k for k in set(self._still) | set(self._was_on)
                        | set(self._pulse_until) if k not in alive]:
                self._forget(key)
        self._live = live
