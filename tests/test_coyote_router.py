"""The Coyote router: avatar parameters -> each slot's two channel levels.

Pinned here: a Float's shaping, a Bool's While on and Pulse, the strongest
of a channel's parameters wins, every slot sent every tick (zeros too), Off
and VRChat going quiet send 0, the Coyotes' own anti-stuck per parameter, a
switched-off channel or unset parameter plays nothing -- and no OGP/Test
floor: it is e-stim. Pure / hardware-free."""

import pytest

from coyote_limits import SLOTS
from coyote_router import CoyoteRouter, bool_level, compute_level, scaled, shape_float


def _s(parameter="Contact/Thigh", sid="p1", **kw):
    """One Float parameter, or a Bool with kind="bool"."""
    base = {"id": sid, "parameter": parameter, "kind": "float", "threshold": 0.0,
            "gain": 1.0, "level": 100, "mode": "hold", "burst_s": 1.0}
    base.update(kw)
    return base


def _c(parameter="Contact/Thigh", enabled=True, sources=None, **kw):
    """A channel played by one Float parameter (or by `sources`)."""
    return {"enabled": enabled,
            "sources": sources if sources is not None else [_s(parameter, **kw)]}


def _b(parameter="Boop", sid="p1", **kw):
    """A channel played by one Bool parameter."""
    return _c(sources=[_s(parameter, sid, kind="bool", **kw)])


def _slots(a=None, b=None, a2=None, b2=None):
    off = {"enabled": False, "sources": []}
    return [{"address": "", "channels": {"A": a or dict(off), "B": b or dict(off)}},
            {"address": "", "channels": {"A": a2 or dict(off), "B": b2 or dict(off)}}]


class TestShaping:
    def test_a_missing_value_takes_its_default(self):
        assert compute_level({}, 0.5) == 0.5          # Starts at 0, Sensitivity 1
        assert compute_level(None, 0.0) == 0.0

    def test_full_maps_to_full_and_half_to_half(self):
        assert compute_level(_s(), 1.0) == 1.0
        assert compute_level(_s(), 0.5) == 0.5

    def test_threshold_then_gain(self):
        assert compute_level(_s(threshold=0.5), 0.4) == 0.0
        assert compute_level(_s(threshold=0.2), 0.6) == 0.4
        assert compute_level(_s(gain=2.0), 0.6) == 1.0

    def test_quantized_to_a_per_cent(self):
        assert compute_level(_s(), 0.3333) == 0.33

    def test_the_sidebars_strength_scales_and_off_is_zero(self):
        assert compute_level(_s(), 1.0, scale=0.5) == 0.5
        assert compute_level(_s(), 1.0, scale=0.0) == 0.0
        assert compute_level(_s(), 1.0, scale=5.0) == 1.0     # never past full

    @pytest.mark.parametrize("bad", [float("nan"), float("inf"), "x", None])
    def test_garbage_is_zero_never_full(self, bad):
        assert compute_level(_s(), bad) == 0.0
        assert shape_float(_s(gain=bad), 1.0) == 0.0
        assert shape_float(_s(threshold=bad), 1.0) == 0.0
        assert scaled(1.0, bad) == 0.0
        assert scaled(bad, 1.0) == 0.0

    def test_a_bools_intensity(self):
        assert bool_level(_s(kind="bool", level=80)) == 0.8
        assert bool_level(_s(kind="bool", level=500)) == 1.0
        assert bool_level(_s(kind="bool", level="x")) == 0.0
        assert bool_level(_s(kind="bool", level=float("nan"))) == 0.0


class FakeEngine:
    def __init__(self, connected=True):
        self.is_connected = connected
        self.sent = []
        self.ended = 0

    def set_levels(self, slot, a, b):
        self.sent.append((slot, a, b))

    def end_all(self):
        self.ended += 1

    def last(self):
        """The newest levels per slot."""
        out = {}
        for slot, a, b in self.sent:
            out[slot] = (a, b)
        return out


class FakeStore:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.packets = 0

    def get_values(self, names):
        return {n: self.values[n] for n in names if n in self.values}

    def get_packets_received(self):
        return self.packets


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def make(slots, values=None, scale=1.0, antistuck=None, connected=True):
    engine = FakeEngine(connected)
    store = FakeStore(values)
    clock = Clock()
    state = {"slots": slots, "scale": scale, "antistuck": antistuck}
    router = CoyoteRouter(engine, get_slots=lambda: state["slots"],
                          get_master_scale=lambda: state["scale"],
                          get_antistuck=lambda: state["antistuck"],
                          clock=clock, param_store=store)
    router._stale.is_stale = lambda: state.get("stale", False)
    router.configure()
    return router, engine, store, clock, state


class TestTick:
    def test_every_slot_is_sent_every_tick_zeros_too(self):
        router, engine, *_ = make(_slots())
        router.tick()
        router.tick()
        assert engine.sent == [(0, 0.0, 0.0), (1, 0.0, 0.0)] * 2
        assert len(engine.last()) == SLOTS

    def test_each_channel_follows_its_own_parameter(self):
        slots = _slots(a=_c("P/A"), b=_c("P/B", gain=2.0),
                       b2=_c("P/B2", threshold=0.5))
        router, engine, store, *_ = make(slots, {"P/A": 0.25, "P/B": 0.3, "P/B2": 0.75})
        router.tick()
        assert engine.last() == {0: (0.25, 0.6), 1: (0.0, 0.25)}
        live = router.live()
        assert live[0]["A"] == {"strength": 0.25, "level": 0.25,
                                "sources": {"p1": {"value": 0.25, "level": 0.25}}}
        assert live[1]["B"]["sources"]["p1"]["value"] == 0.75

    def test_one_parameter_can_play_two_channels(self):
        slots = _slots(a=_c("P"), a2=_c("P"))
        router, engine, *_ = make(slots, {"P": 0.5})
        router.tick()
        assert engine.last() == {0: (0.5, 0.0), 1: (0.5, 0.0)}

    def test_the_strongest_parameter_wins(self):
        ch = _c(sources=[_s("P", "p1"), _s("Q", "p2", gain=2.0), _s("R", "p3")])
        router, engine, store, *_ = make(_slots(a=ch), {"P": 0.3, "Q": 0.2, "R": 0.1})
        router.tick()
        assert engine.last()[0][0] == 0.4                  # Q: 0.2 x 2
        store.values["P"] = 0.9
        router.tick()
        assert engine.last()[0][0] == 0.9
        per = router.live()[0]["A"]["sources"]
        assert set(per) == {"p1", "p2", "p3"}
        assert per["p3"] == {"value": 0.1, "level": 0.1}

    def test_a_float_and_a_bool_together(self):
        ch = _c(sources=[_s("Near", "p1"), _s("Boop", "p2", kind="bool", level=70)])
        router, engine, store, *_ = make(_slots(a=ch), {"Near": 0.2, "Boop": False})
        router.tick()
        assert engine.last()[0][0] == 0.2
        store.values["Boop"] = True
        router.tick()
        assert engine.last()[0][0] == 0.7

    def test_a_channel_switched_off_or_a_parameter_unset_plays_nothing(self):
        slots = _slots(a=_c("P", enabled=False), b=_c(""))
        router, engine, *_ = make(slots, {"P": 1.0, "": 1.0})
        router.tick()
        assert engine.last()[0] == (0.0, 0.0)

    def test_enabled_must_be_a_real_true(self):
        router, engine, *_ = make(_slots(a=_c("P", enabled="yes"), b=_c("P", enabled=1)),
                                  {"P": 1.0})
        router.tick()
        assert engine.last()[0] == (0.0, 0.0)

    def test_a_channel_with_no_parameter_plays_nothing(self):
        router, engine, *_ = make(_slots(a=_c(sources=[])), {"P": 1.0})
        router.tick()
        assert engine.last()[0] == (0.0, 0.0)

    def test_a_parameter_the_avatar_does_not_send_is_zero(self):
        router, engine, *_ = make(_slots(a=_c("Missing")), {})
        router.tick()
        assert engine.last()[0] == (0.0, 0.0)

    def test_off_sends_zero(self):
        router, engine, _store, _clock, state = make(_slots(a=_c("P")), {"P": 1.0})
        router.tick()
        assert engine.last()[0] == (1.0, 0.0)
        state["scale"] = 0.0
        router.tick()
        assert engine.last()[0] == (0.0, 0.0)
        assert router.live()[0]["A"] == {"strength": 0.0, "level": 0.0, "sources": {}}

    def test_vrchat_going_quiet_sends_zero(self):
        router, engine, _store, _clock, state = make(_slots(a=_c("P")), {"P": 1.0})
        state["stale"] = True
        router.tick()
        assert engine.last()[0] == (0.0, 0.0)

    def test_off_ends_feel_it_the_moment_it_begins(self):
        # Feel it plays inside the engine, past the levels: Off has to end
        # it there, once, when it begins -- not on every tick
        router, engine, _store, _clock, state = make(_slots(a=_c("P")), {"P": 1.0})
        router.tick()
        assert engine.ended == 0
        state["scale"] = 0.0
        router.tick()
        router.tick()
        assert engine.ended == 1
        state["scale"] = 1.0
        router.tick()
        state["scale"] = 0.0
        router.tick()
        assert engine.ended == 2

    def test_off_ends_feel_it_with_vrchat_closed_too(self):
        # VRChat not running: "quiet" is true already, so Off needs its own
        # edge -- and Feel it has to work in that state, it is how the
        # strength gets set before VRChat is even started
        router, engine, _store, _clock, state = make(_slots(a=_c("P")), {"P": 1.0})
        state["stale"] = True
        router.tick()
        router.tick()
        assert engine.ended == 0                # quiet alone leaves Feel it be
        state["scale"] = 0.0
        router.tick()
        assert engine.ended == 1

    def test_a_broken_scale_is_off(self):
        router, engine, _store, _clock, state = make(_slots(a=_c("P")), {"P": 1.0})
        state["scale"] = float("nan")
        router.tick()
        assert engine.last()[0] == (0.0, 0.0)

    def test_nothing_is_sent_while_no_coyote_is_connected(self):
        router, engine, *_ = make(_slots(a=_c("P")), {"P": 1.0}, connected=False)
        router.tick()
        assert engine.sent == []
        assert router.live()[0]["A"]["level"] == 0.0

    def test_there_is_no_test_floor(self):
        # the VR menu's OGP/Test pulse is for motors: the router takes no
        # such getter at all
        import inspect
        assert "test" not in " ".join(inspect.signature(CoyoteRouter.__init__).parameters)


class TestAntiStuck:
    ON = {"enabled": True, "active_s": 1, "peaked_s": 10}

    def test_a_contact_frozen_part_way_is_cut_and_a_new_value_brings_it_back(self):
        router, engine, store, clock, _state = make(
            _slots(a=_c("P")), {"P": 0.5}, antistuck=self.ON)
        router.tick()
        assert engine.last()[0][0] == 0.5
        clock.t += 1.5
        router.tick()
        assert engine.last()[0][0] == 0.0
        store.values["P"] = 0.6
        router.tick()
        assert engine.last()[0][0] == 0.6

    def test_each_parameter_has_its_own_clock(self):
        router, engine, store, clock, _state = make(
            _slots(a=_c("P"), b=_c("Q")),
            {"P": 0.5, "Q": 0.5}, antistuck=self.ON)
        router.tick()
        clock.t += 0.8
        store.values["Q"] = 0.4               # Q moved, P didn't
        router.tick()
        clock.t += 0.4
        router.tick()
        assert engine.last()[0] == (0.0, 0.4)

    def test_held_at_the_top_fades_after_the_longer_fuse(self):
        router, engine, _store, clock, _state = make(
            _slots(a=_c("P")), {"P": 1.0}, antistuck=self.ON)
        router.tick()
        clock.t += 5.0
        router.tick()
        assert engine.last()[0][0] == 1.0
        clock.t += 30.0
        router.tick()
        assert engine.last()[0][0] == 0.0

    def test_a_bool_held_on_fades_after_the_longer_fuse(self):
        router, engine, _store, clock, _state = make(
            _slots(a=_b("Boop")), {"Boop": True}, antistuck=self.ON)
        router.tick()
        clock.t += 5.0
        router.tick()
        assert engine.last()[0][0] == 1.0
        clock.t += 30.0
        router.tick()
        assert engine.last()[0][0] == 0.0

    def test_switched_off_never_cuts(self):
        router, engine, _store, clock, _state = make(
            _slots(a=_c("P")), {"P": 0.5},
            antistuck={"enabled": False, "active_s": 1, "peaked_s": 10})
        router.tick()
        clock.t += 100.0
        router.tick()
        assert engine.last()[0][0] == 0.5


class TestBool:
    def test_while_on_plays_its_intensity_as_long_as_it_is_on(self):
        router, engine, store, clock, _ = make(_slots(a=_b("Boop", level=60)), {"Boop": False})
        router.tick()
        assert engine.last()[0][0] == 0.0
        store.values["Boop"] = True
        router.tick()
        clock.t += 3.0
        router.tick()
        assert engine.last()[0][0] == 0.6
        assert router.live()[0]["A"]["sources"]["p1"] == {"value": 1.0, "level": 0.6}
        store.values["Boop"] = False
        router.tick()
        assert engine.last()[0][0] == 0.0

    @pytest.mark.parametrize("on", [True, 1, 1.0, 0.9])
    def test_on_is_a_real_true_or_a_number_past_half(self, on):
        router, engine, *_ = make(_slots(a=_b("Boop")), {"Boop": on})
        router.tick()
        assert engine.last()[0][0] == 1.0

    @pytest.mark.parametrize("off", [False, 0, 0.4, "yes", None, float("nan")])
    def test_anything_else_is_off(self, off):
        router, engine, *_ = make(_slots(a=_b("Boop")), {"Boop": off})
        router.tick()
        assert engine.last()[0][0] == 0.0

    def test_a_pulse_plays_its_length_however_long_it_stays_on(self):
        router, engine, store, clock, _ = make(
            _slots(a=_b("Boop", mode="burst", burst_s=0.5, level=80)), {"Boop": False})
        router.tick()
        store.values["Boop"] = True
        router.tick()
        assert engine.last()[0][0] == 0.8
        clock.t += 0.4
        router.tick()
        assert engine.last()[0][0] == 0.8
        clock.t += 0.2                     # past its length, still on
        router.tick()
        assert engine.last()[0][0] == 0.0

    def test_a_short_touch_still_plays_the_whole_pulse(self):
        router, engine, store, clock, _ = make(
            _slots(a=_b("Boop", mode="burst", burst_s=1.0)), {"Boop": False})
        router.tick()
        store.values["Boop"] = True
        router.tick()
        store.values["Boop"] = False
        clock.t += 0.5
        router.tick()
        assert engine.last()[0][0] == 1.0
        clock.t += 0.6
        router.tick()
        assert engine.last()[0][0] == 0.0

    def test_each_new_touch_starts_a_pulse_again(self):
        router, engine, store, clock, _ = make(
            _slots(a=_b("Boop", mode="burst", burst_s=0.5)), {"Boop": False})
        router.tick()
        for _ in range(3):
            store.values["Boop"] = True
            router.tick()
            assert engine.last()[0][0] == 1.0
            store.values["Boop"] = False
            clock.t += 0.6
            router.tick()
            assert engine.last()[0][0] == 0.0

    def test_already_on_when_first_seen_is_no_touch(self):
        # just added, or a Coyote just connected: nothing by surprise
        router, engine, store, clock, state = make(
            _slots(a=_b("Boop", mode="burst", burst_s=0.5)), {"Boop": True})
        router.tick()
        assert engine.last()[0][0] == 0.0
        engine.is_connected = False
        router.tick()
        engine.is_connected = True
        router.tick()
        assert engine.last()[0][0] == 0.0
        store.values["Boop"] = False
        router.tick()
        store.values["Boop"] = True
        router.tick()
        assert engine.last()[0][0] == 1.0            # a real touch

    def test_still_on_when_output_comes_back_is_no_new_touch(self):
        router, engine, store, clock, state = make(
            _slots(a=_b("Boop", mode="burst", burst_s=0.5)), {"Boop": False})
        router.tick()
        store.values["Boop"] = True
        router.tick()
        clock.t += 1.0
        router.tick()
        assert engine.last()[0][0] == 0.0
        state["scale"] = 0.0
        router.tick()
        state["scale"] = 1.0
        router.tick()
        assert engine.last()[0][0] == 0.0
        state["stale"] = True
        router.tick()
        state["stale"] = False
        router.tick()
        assert engine.last()[0][0] == 0.0

    def test_off_cuts_a_pulse_and_it_does_not_come_back(self):
        router, engine, store, clock, state = make(
            _slots(a=_b("Boop", mode="burst", burst_s=5.0)), {"Boop": False})
        router.tick()
        store.values["Boop"] = True
        router.tick()
        assert engine.last()[0][0] == 1.0
        state["scale"] = 0.0
        router.tick()
        assert engine.last()[0][0] == 0.0
        state["scale"] = 1.0
        router.tick()
        assert engine.last()[0][0] == 0.0

    def test_a_removed_parameter_is_forgotten(self):
        router, engine, store, clock, state = make(
            _slots(a=_b("Boop", mode="burst", burst_s=5.0)), {"Boop": False})
        router.tick()
        store.values["Boop"] = True
        router.tick()
        state["slots"] = _slots(a=_c(sources=[]))
        router.tick()
        assert router._pulse_until == {} and router._was_on == {}
        assert engine.last()[0][0] == 0.0


class TestWaking:
    def test_only_its_own_contacts_wake_it(self):
        router, *_ = make(_slots(a=_c("Contact/Thigh")))
        router._wake.clear()
        router.notify("/avatar/parameters/Something/Else")
        assert not router._wake.is_set()
        router.notify("/avatar/parameters/Contact/Thigh")
        assert router._wake.is_set()

    def test_configure_follows_a_renamed_contact(self):
        router, _engine, _store, _clock, state = make(_slots(a=_c("Old")))
        state["slots"] = _slots(a=_c("New"))
        router.configure()
        router._wake.clear()
        router.notify("/avatar/parameters/Old")
        assert not router._wake.is_set()
        router.notify("/avatar/parameters/New")
        assert router._wake.is_set()

    def test_every_parameter_of_a_channel_wakes_it(self):
        ch = _c(sources=[_s("P", "p1"), _s("Q", "p2", kind="bool")])
        router, *_ = make(_slots(b2=ch))
        for name in ("P", "Q"):
            router._wake.clear()
            router.notify(f"/avatar/parameters/{name}")
            assert router._wake.is_set()
