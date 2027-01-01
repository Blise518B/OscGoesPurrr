"""SuitsRouter reads the avatar once and feeds both suits. Pinned here:
contacts reach the right bHaptics dots and OWO muscles, the strength
scales both, Off and VRChat going quiet silence both (once), a dot with a
mixer plays its sources too (and OWO never does), the page's
test holds play while VRChat is quiet but never while Off, and a suit
that's switched off or not connected gets nothing."""

import pytest

import body_map
from parameter_store import ParameterStore
from settings.suits import SuitsSettingsManager
from suits_router import SuitsRouter, owo_intensity


class FakeBh:
    def __init__(self, positions=("VestFront", "VestBack")):
        self.is_connected = True
        self._positions = set(positions)
        self.frames = {}
        self.ends = 0

    def connected_positions(self):
        return set(self._positions)

    def submit_frame(self, position, dots):
        self.frames[position] = list(dots)

    def end_all(self):
        self.ends += 1


class FakeOwo:
    def __init__(self):
        self.is_connected = True
        self.active = None
        self.freq = None
        self.ends = 0

    def set_active(self, muscles, frequency):
        self.active = dict(muscles)
        self.freq = frequency

    def end_all(self):
        self.ends += 1


class Stale:
    def __init__(self):
        self.value = False

    def is_stale(self):
        return self.value


class Clock:
    def __init__(self):
        self.t = 10.0

    def __call__(self):
        return self.t


@pytest.fixture
def rig():
    store = ParameterStore()
    bh, owo = FakeBh(), FakeOwo()
    scale = {"v": 1.0}
    clock = Clock()
    r = SuitsRouter(bh, owo, get_master_scale=lambda: scale["v"], clock=clock,
                    param_store=store)
    r._stale = Stale()
    cfg = SuitsSettingsManager().snapshot()
    _safety(r, cfg, dict(TOY_SAFETY, enabled=False))     # each test says if it's on
    return r, store, bh, owo, scale, cfg, clock


# Anti-stuck's defaults; each kind has its own (antistuck.py).
TOY_SAFETY = {"enabled": True, "active_s": 1, "peaked_s": 10}


def _safety(r, cfg, block, kinds=("bhaptics", "owo", "trackers"), **on):
    """Give `kinds` the anti-stuck `block` and hand the router the snapshot."""
    for kind in kinds:
        cfg[kind]["antistuck"] = dict(block)
    r.configure(cfg, bhaptics_on=on.get("bhaptics_on", True),
                owo_on=on.get("owo_on", True))


def test_a_contact_reaches_both_suits(rig):
    r, store, bh, owo, _scale, _cfg, _clock = rig
    pos, cells = body_map.OWO_REGIONS["Pectoral_L"]
    store.update_parameter(f"bOSC/v2/{pos}/{cells[0]}/others", True)
    r.tick()
    assert bh.frames["VestFront"][cells[0]] == 100
    assert sum(bh.frames["VestFront"]) == 100
    assert bh.frames["VestBack"] == [0] * 20
    assert owo.active == {"Pectoral_L": 100}
    assert owo.freq == 50
    assert r.live()["owo"]["Pectoral_L"] == 1.0


def test_strength_scales_both(rig):
    r, store, bh, owo, scale, _cfg, _clock = rig
    store.update_parameter("owo_suit_Arm_R", 1.0)
    store.update_parameter("bOSC/v2/VestBack/0/self", True)
    scale["v"] = 0.5
    r.tick()
    assert bh.frames["VestBack"][0] == 50
    # The back dot sits in Dorsal_L's patch, so OWO feels it too.
    assert owo.active == {"Arm_R": 50, "Dorsal_L": 50}


def test_owo_follows_its_muscle_top(rig):
    r, store, _bh, owo, _scale, cfg, _clock = rig
    cfg["owo"]["muscles"]["Arm_R"]["max"] = 40
    r.configure(cfg, True, True)
    store.update_parameter("owo_suit_Arm_R", 0.5)
    r.tick()
    assert owo.active == {"Arm_R": 20}


def test_off_silences_both_once(rig):
    r, store, bh, owo, scale, _cfg, _clock = rig
    store.update_parameter("owo_suit_Arm_R", 1.0)
    r.tick()
    scale["v"] = 0.0
    r.tick()
    r.tick()
    assert bh.ends == 1 and owo.ends == 1
    assert owo.active == {}
    assert all(v == 0 for frame in bh.frames.values() for v in frame)


def test_vrchat_going_quiet_silences_both(rig):
    r, store, bh, owo, _scale, _cfg, _clock = rig
    store.update_parameter("bOSC/v2/VestFront/1/others", True)
    r.tick()
    r._stale.value = True
    r.tick()
    assert bh.ends == 1 and owo.ends == 1
    assert bh.frames["VestFront"] == [0] * 20
    r._stale.value = False
    r.tick()
    assert bh.frames["VestFront"][1] == 100


def test_test_holds_play_while_quiet_but_not_while_off(rig):
    r, _store, bh, _owo, scale, _cfg, clock = rig
    r._stale.value = True
    r.hold_dot("VestBack", 3, 1.0)
    r.tick()
    assert bh.frames["VestBack"][3] == 30
    clock.t += 2.0
    r.tick()
    assert bh.frames["VestBack"][3] == 0
    r.hold_position("VestFront", 1.0)
    scale["v"] = 0.0
    r.tick()
    assert bh.frames["VestFront"] == [0] * 20


def test_a_stuck_mid_range_contact_is_cut_after_a_second(rig):
    r, store, bh, owo, _scale, cfg, clock = rig
    _safety(r, cfg, TOY_SAFETY)
    store.update_parameter("bOSC_v1_VestBack_19", 0.5)
    store.update_parameter("owo_suit_Arm_R", 0.5)
    r.tick()
    assert bh.frames["VestBack"][19] == 50 and owo.active["Arm_R"] == 50
    clock.t += 0.9
    r.tick()
    assert bh.frames["VestBack"][19] == 50
    clock.t += 0.2
    r.tick()
    assert bh.frames["VestBack"] == [0] * 20
    assert owo.active == {}                        # EMS too
    store.update_parameter("bOSC_v1_VestBack_19", 0.52)    # a new value: back at once
    r.tick()
    assert bh.frames["VestBack"][19] == 52


def test_a_held_full_contact_gets_ten_seconds_then_fades(rig):
    r, store, bh, _owo, _scale, cfg, clock = rig
    _safety(r, cfg, TOY_SAFETY)
    store.update_parameter("bOSC/v2/VestBack/0/others", True)
    r.tick()
    clock.t += 9.9
    r.tick()
    assert bh.frames["VestBack"][0] == 100
    clock.t += 1.6                                 # halfway down the 3 s fade
    r.tick()
    assert bh.frames["VestBack"][0] == 50
    clock.t += 2.0
    r.tick()
    assert bh.frames["VestBack"][0] == 0


def test_a_frozen_contact_doesnt_silence_a_live_one_under_it(rig):
    r, store, bh, _owo, _scale, cfg, clock = rig
    _safety(r, cfg, TOY_SAFETY)
    pos, cells = body_map.OWO_REGIONS["Dorsal_L"]
    node = cells[0]
    store.update_parameter(f"bOSC_v1_{pos}_{node}", 0.6)      # frozen
    for step in range(12):                                    # OWO's, moving
        store.update_parameter("owo_suit_Dorsal_L", 0.30 + 0.01 * (step % 2))
        r.tick()
        clock.t += 0.1
    assert bh.frames[pos][node] in (30, 31)


def test_anti_stuck_off_holds_and_turning_it_on_starts_the_fuse(rig):
    r, store, bh, _owo, _scale, cfg, clock = rig
    safety = dict(TOY_SAFETY, enabled=False)
    _safety(r, cfg, safety)
    store.update_parameter("bOSC_v1_VestFront_3", 0.5)
    r.hold_dot("VestBack", 3, 30.0)
    r.tick()
    clock.t += 20.0
    r.tick()
    assert bh.frames["VestFront"][3] == 50
    _safety(r, cfg, dict(safety, enabled=True))
    r.tick()
    assert bh.frames["VestFront"][3] == 50         # not cut on the spot
    clock.t += 1.0
    r.tick()
    assert bh.frames["VestFront"][3] == 0
    assert bh.frames["VestBack"][3] == 30          # the page's test hold is never cut


def test_each_suit_has_its_own_anti_stuck(rig):
    """bHaptics' off, OWO's on (Blise's ask, 2026-11-17: "some of them may
    want different settings"): the same frozen contact keeps the suit
    buzzing and is cut on the EMS."""
    r, store, bh, owo, _scale, cfg, clock = rig
    _safety(r, cfg, dict(TOY_SAFETY, enabled=False), kinds=("bhaptics",))
    _safety(r, cfg, TOY_SAFETY, kinds=("owo",))
    store.update_parameter("bOSC_v1_VestBack_19", 0.5)
    store.update_parameter("owo_suit_Arm_R", 0.5)
    r.tick()
    clock.t += 1.5
    r.tick()
    assert bh.frames["VestBack"][19] == 50
    assert owo.active == {}


def test_each_suit_has_its_own_timers(rig):
    r, store, bh, owo, _scale, cfg, clock = rig
    _safety(r, cfg, dict(TOY_SAFETY, active_s=3), kinds=("bhaptics",))
    _safety(r, cfg, TOY_SAFETY, kinds=("owo",))
    store.update_parameter("bOSC_v1_VestBack_19", 0.5)
    store.update_parameter("owo_suit_Arm_R", 0.5)
    r.tick()
    clock.t += 1.5
    r.tick()
    assert bh.frames["VestBack"][19] == 50 and owo.active == {}
    clock.t += 2.0
    r.tick()
    assert bh.frames["VestBack"] == [0] * 20


def test_a_switched_off_or_unconnected_suit_gets_nothing(rig):
    r, store, bh, owo, _scale, cfg, _clock = rig
    store.update_parameter("owo_suit_Lumbar_L", 1.0)
    r.configure(cfg, bhaptics_on=False, owo_on=True)
    r.tick()
    assert bh.frames == {}
    assert owo.active == {"Lumbar_L": 100}
    owo.is_connected = False
    owo.active = None
    r.tick()
    assert owo.active is None


def test_only_connected_positions_are_submitted(rig):
    r, store, bh, _owo, _scale, _cfg, _clock = rig
    store.update_parameter("bOSC/v2/ForearmL/0/others", True)
    r.tick()
    assert "ForearmL" not in bh.frames
    bh._positions.add("ForearmL")
    r.tick()
    assert bh.frames["ForearmL"][0] == 100


def test_sharing_switches_are_honoured(rig):
    r, store, bh, owo, _scale, cfg, _clock = rig
    cfg["bhaptics"]["follow_owo"] = False
    cfg["owo"]["follow_bhaptics"] = False
    r.configure(cfg, True, True)
    store.update_parameter("owo_suit_Pectoral_R", 1.0)
    pos, cells = body_map.OWO_REGIONS["Dorsal_L"]
    store.update_parameter(f"bOSC/v2/{pos}/{cells[0]}/others", True)
    r.tick()
    assert sum(bh.frames["VestFront"]) == 0
    assert owo.active == {"Pectoral_R": 100}


def test_notify_wakes_only_for_body_keys(rig):
    r = rig[0]
    r._wake.clear()
    r.notify("SomethingElse")
    assert not r._wake.is_set()
    r.notify("/avatar/parameters/owo_suit_Arm_L")
    assert r._wake.is_set()
    r._wake.clear()
    r.notify("OGB/Orf/Mouth/PenOthers")
    assert r._wake.is_set()


def test_owo_intensity_edges():
    cfg = {"enabled": True, "max": 80}
    assert owo_intensity(1.0, cfg, 1.0) == 80
    assert owo_intensity(0.01, cfg, 1.0) == 0          # dead zone
    assert owo_intensity(float("nan"), cfg, 1.0) == 0
    assert owo_intensity(1.0, {"enabled": False, "max": 80}, 1.0) == 0
    assert owo_intensity(5.0, cfg, 3.0) == 80
    assert owo_intensity(1.0, cfg, 0.0) == 0


# ---- mixers (suit_mixer.py) -----------------------------------------------------

def _mixer(r, cfg, sources=({"parameter": "Tail", "threshold": 0.0},), **mixer):
    import suit_mixer
    cfg["bhaptics"]["mixers"] = suit_mixer.clean_mixers(
        [{"points": ["VestFront/2", "VestFront/3"], "sources": list(sources), **mixer}])
    r.configure(cfg, bhaptics_on=True, owo_on=True)


def test_a_pull_plays_the_mixers_dots_and_never_owo(rig):
    r, store, bh, owo, _scale, cfg, _clock = rig
    _mixer(r, cfg)
    store.update_parameter("Tail_Stretch", 0.6)
    r.tick()
    assert bh.frames["VestFront"][:5] == [0, 0, 60, 60, 0]
    assert sum(bh.frames["VestBack"]) == 0
    assert owo.active == {}
    assert r.live()["frame"]["VestFront"][2] == 0.6


def test_touch_and_pull_add_up_and_owo_keeps_the_whole_touch(rig):
    r, store, bh, owo, _scale, cfg, _clock = rig
    _mixer(r, cfg)
    store.update_parameter("Tail_Stretch", 0.25)
    store.update_parameter("bOSC/v2/VestFront/2/others", True)
    r.tick()
    assert bh.frames["VestFront"][2:4] == [75, 25]       # half the touch, and the pull
    assert owo.active == {"Pectoral_L": 100}


def test_an_avatar_without_the_bone_plays_the_touch_as_usual(rig):
    r, store, bh, _owo, _scale, cfg, _clock = rig
    _mixer(r, cfg)
    store.update_parameter("bOSC/v2/VestFront/2/others", True)
    r.tick()
    assert bh.frames["VestFront"][2:4] == [100, 0]


def test_a_mixed_dot_keeps_every_dots_rules(rig):
    r, store, bh, _owo, scale, cfg, _clock = rig
    _mixer(r, cfg)
    store.update_parameter("Tail_Stretch", 1.0)
    cfg["bhaptics"]["devices"]["VestFront"]["intensity"] = 50
    scale["v"] = 0.5
    _mixer(r, cfg)
    r.tick()
    assert bh.frames["VestFront"][2] == 25               # the part's and the sidebar's
    cfg["bhaptics"]["devices"]["VestFront"]["enabled"] = False
    _mixer(r, cfg)
    r.tick()
    assert bh.frames["VestFront"] == [0] * 20


def test_off_and_a_quiet_vrchat_silence_a_pull(rig):
    r, store, bh, _owo, scale, cfg, _clock = rig
    _mixer(r, cfg)
    store.update_parameter("Tail_Stretch", 1.0)
    r.tick()
    r._stale.value = True
    r.tick()
    assert bh.ends == 1 and bh.frames["VestFront"] == [0] * 20
    assert r.live()["frame"]["VestFront"] == (0.0,) * 20
    r._stale.value = False
    r.tick()
    assert bh.frames["VestFront"][2] == 100
    scale["v"] = 0.0
    r.tick()
    assert bh.ends == 2 and bh.frames["VestFront"] == [0] * 20


def test_a_pull_left_frozen_is_cut_and_one_still_held_gets_longer(rig):
    r, store, bh, _owo, _scale, cfg, clock = rig
    _mixer(r, cfg)
    _safety(r, cfg, TOY_SAFETY)
    store.update_parameter("Tail_Stretch", 0.5)          # posed, or its holder left
    r.tick()
    clock.t += 1.1
    r.tick()
    assert bh.frames["VestFront"][2] == 0
    store.update_parameter("Tail_IsGrabbed", True)       # somebody holds it there
    r.tick()
    assert bh.frames["VestFront"][2] == 50
    clock.t += 7.0
    r.tick()
    assert bh.frames["VestFront"][2] == 50
    clock.t += 30.0
    r.tick()
    assert bh.frames["VestFront"][2] == 0
    store.update_parameter("Tail_Stretch", 0.7)          # it moved: it plays again
    r.tick()
    assert bh.frames["VestFront"][2] == 70


def test_anti_stuck_looks_at_what_came_in_not_at_what_is_left_of_it(rig):
    """Under Starts at nothing plays, and the timer still runs."""
    r, store, bh, _owo, _scale, cfg, clock = rig
    _mixer(r, cfg, [{"parameter": "Tail", "threshold": 0.4, "gain": 5}])
    _safety(r, cfg, TOY_SAFETY)
    for stretch in (0.3, 0.6):
        store.update_parameter("Tail_Stretch", stretch)
        r.tick()
    assert bh.frames["VestFront"][2] == 100
    clock.t += 1.1
    r.tick()
    assert bh.frames["VestFront"][2] == 0


def test_the_sources_test_plays_through_the_mixer(rig):
    r, _store, bh, _owo, scale, cfg, clock = rig
    _mixer(r, cfg, [{"id": "s1", "parameter": "Tail", "level": 40}], id="m1")
    r._stale.value = True                                # no VRChat needed
    scale["v"] = 0.5
    r.hold_source("m1", "s1", 5.0)
    r.tick()
    assert bh.frames["VestFront"][:5] == [0, 0, 19, 19, 0]     # (1 - 0.05) * 40 % * 50 %
    scale["v"] = 0.0
    r.tick()
    assert bh.frames["VestFront"] == [0] * 20            # never while Off
    scale["v"] = 1.0
    r.tick()
    assert bh.frames["VestFront"][2] == 38
    r.hold_source("m1", "s1", None)
    r.tick()
    assert bh.frames["VestFront"] == [0] * 20
    r.hold_source("m1", "s1", 5.0)
    clock.t += 5.1
    r.tick()
    assert bh.frames["VestFront"] == [0] * 20            # lets go by itself


def test_notify_wakes_for_a_mixers_parameters(rig):
    r, _store, _bh, _owo, _scale, cfg, _clock = rig
    _mixer(r, cfg)
    for address, wakes in (("/avatar/parameters/Tail_Stretch", True),
                           ("/avatar/parameters/Tail_IsGrabbed", True),
                           ("/avatar/parameters/VF9_Tail_Stretch", True),
                           ("/avatar/parameters/Tail_Angle", False)):
        r._wake.clear()
        r.notify(address)
        assert r._wake.is_set() is wakes, address


def test_what_anti_stuck_let_go_of_is_told_to_the_page(rig):
    r, store, _bh, _owo, _scale, cfg, clock = rig
    _mixer(r, cfg, [{"id": "s1", "parameter": "Tail"}], id="m1")
    _safety(r, cfg, TOY_SAFETY)
    store.update_parameter("Tail_Stretch", 0.5)
    r.tick()
    assert r.live()["stuck"] == frozenset()
    clock.t += 1.1
    r.tick()
    assert r.live()["stuck"] == {("m1", "s1")}
    store.update_parameter("Tail_Stretch", 0.6)
    r.tick()
    assert r.live()["stuck"] == frozenset()


def test_a_test_while_vrchat_is_quiet_doesnt_wake_a_frozen_source(rig):
    r, store, bh, _owo, _scale, cfg, clock = rig
    _mixer(r, cfg, [{"id": "s1", "parameter": "Tail"}, {"id": "s2", "parameter": "Ear"}], id="m1")
    _safety(r, cfg, TOY_SAFETY)
    store.update_parameter("Tail_Stretch", 0.5)
    r.tick()
    clock.t += 1.1
    r.tick()
    assert bh.frames["VestFront"][2] == 0              # frozen: cut
    r._stale.value = True
    r.hold_source("m1", "s2", 5.0)
    r.tick()
    r.hold_source("m1", "s2", None)
    r._stale.value = False
    r.tick()
    assert bh.frames["VestFront"][2] == 0              # the same value: still cut
