"""suit_mixer.py: what plays a bHaptics dot besides its own touch. Pinned
here: which dots a mixer has and how it is named, that nothing unreadable
gets past the cleaning, how a picked name becomes a PhysBone / Float / Bool,
VRCFury's renaming, the maths of one tick, and the offer for an avatar's
chest PhysBones."""

import pytest

import body_map
import suit_mixer as sm
from suit_mixer import NameFinder

PULLED = {"Tail_IsGrabbed": True, "Tail_IsPosed": False, "Tail_Angle": 0.2,
          "Tail_Stretch": 0.5, "Tail_Squish": 0.0}


def source(**kw):
    return sm.clean_source({"kind": "physbone", "parameter": "Tail", "threshold": 0.0, **kw})


# ---- dots ------------------------------------------------------------------

def test_a_mixer_keeps_only_dots_that_exist_each_once_in_the_bodys_order():
    points = ["VestBack/1", "VestFront/19", "VestFront/20", "VestFront/2", "VestFront/2",
              "Tail/0", "VestFront/-1", "VestFront/x", "VestFront", "HandL/³", None, 7]
    assert sm.clean_points(points) == ["VestFront/2", "VestFront/19", "VestBack/1"]
    assert sm.clean_points("VestFront/2") == []


def test_a_dot_is_in_one_mixer_only():
    first, second = sm.clean_mixers([
        {"points": ["VestFront/2", "VestFront/3"], "sources": [{}]},
        {"points": ["VestFront/3", "VestFront/6"], "sources": [{}]}])
    assert first["points"] == ["VestFront/2", "VestFront/3"]
    assert second["points"] == ["VestFront/6"]
    assert first["id"] != second["id"]


def test_a_mixer_without_a_dot_or_a_source_isnt_kept():
    assert sm.clean_mixers([{"points": ["VestFront/2"]}, {"sources": [{}]}, None, "x"]) == []
    assert sm.clean_mixers({"points": ["VestFront/2"]}) == []


def test_a_mixer_is_named_by_its_dots():
    chest = [f"VestFront/{i}" for i in body_map.OWO_REGIONS["Pectoral_L"][1]]
    assert sm.label_of(chest) == "Left chest"
    assert sm.label_of(chest[:2]) == "Left chest · 2 dots"
    assert sm.label_of(chest[:1]) == "Left chest · dot 3"
    assert sm.label_of(chest + ["VestFront/0"]) == "Vest front · 5 dots"
    assert sm.label_of([f"Head/{i}" for i in range(6)]) == "Head"
    assert sm.label_of(["HandL/0", "HandR/0"]) == "Left hand + Right hand · 2 dots"
    assert sm.label_of(["HandL/0", "HandR/0", "Head/0"]) == "3 parts · 3 dots"


def test_the_patch_around_a_dot():
    assert sm.patch_of("VestFront", 6) == (
        "Left chest", ["VestFront/2", "VestFront/3", "VestFront/6", "VestFront/7"])
    assert sm.patch_of("HandL", 1) == ("Left hand", ["HandL/0", "HandL/1", "HandL/2"])


# ---- cleaning ----------------------------------------------------------------

@pytest.mark.parametrize("junk", [None, "loud", [], {}, float("nan"), float("inf"),
                                  int("9" * 400)])
def test_an_unreadable_number_is_its_default(junk):
    s = sm.clean_source({"threshold": junk, "gain": junk, "level": junk})
    assert (s["threshold"], s["gain"], s["level"]) == (0.05, 1.0, 100)
    assert sm.clean_mixer({"touch": junk})["touch"] == 50


def test_values_stay_inside_their_range():
    s = sm.clean_source({"threshold": 9, "gain": 1000, "level": -5})
    assert (s["threshold"], s["gain"], s["level"]) == (1.0, 5.0, 0)


def test_a_source_has_its_bones_own_name():
    assert sm.clean_source({"kind": "physbone", "parameter": "/avatar/parameters/Tail_Stretch"}
                           )["parameter"] == "Tail"
    assert sm.clean_source({"kind": "float", "parameter": "Tail_Stretch"}
                           )["parameter"] == "Tail_Stretch"


def test_sources_keep_their_ids_and_stop_at_the_most():
    m = sm.clean_mixer({"sources": [{"id": "a"}, {"id": "a"}, {}] + [{}] * 20})
    ids = [s["id"] for s in m["sources"]]
    assert ids[0] == "a" and len(set(ids)) == len(ids) == sm.MAX_SOURCES


# ---- names -----------------------------------------------------------------------

def test_a_picked_bone_state_is_that_bone():
    assert sm.guess_source("Tail_Stretch", PULLED, 0.5) == {
        "kind": "physbone", "parameter": "Tail", "what": "Stretch", "held_only": False}
    assert sm.guess_source("Tail_IsGrabbed", PULLED, True)["what"] == "IsGrabbed"
    # a bone swings by itself: its angle counts only while it is held
    assert sm.guess_source("Tail_Angle", PULLED, 0.2)["held_only"] is True
    assert sm.guess_source("Tail", PULLED)["kind"] == "physbone"


def test_a_name_that_only_ends_like_a_bone_is_a_float():
    names = {"Jaw_Angle": 0.3, "Jaw_Stretch2": 0.0}
    assert sm.guess_source("Jaw_Angle", names, 0.3) == {"kind": "float",
                                                        "parameter": "Jaw_Angle"}


@pytest.mark.parametrize("names", [None, {"Ear_Stretch": 0.0}])
def test_a_name_the_avatar_doesnt_have_is_taken_for_a_bone(names):
    """Typed for another avatar: as a Float of a bone's own name it would
    never play, VRChat sends nothing under that."""
    assert sm.guess_source("Tail", names) == {
        "kind": "physbone", "parameter": "Tail", "what": "Stretch", "held_only": False}
    assert sm.guess_source("Tail_Squish", names)["what"] == "Squish"
    assert sm.guess_source("Tail_Angle", names) == {
        "kind": "physbone", "parameter": "Tail", "what": "Angle", "held_only": True}


def test_a_bool_is_told_by_its_value():
    assert sm.guess_source("Boop", {"Boop": True}, True)["kind"] == "bool"
    assert sm.guess_source("Boop", {"Boop": 1.0}, 1.0)["kind"] == "float"


def test_switching_kind_keeps_the_parameter():
    bone = source(what="Squish")
    there = sm.switch_kind(bone, "float")
    assert there["parameter"] == "Tail_Squish"
    back = sm.switch_kind({**bone, **there}, "physbone")
    assert (back["parameter"], back["what"]) == ("Tail", "Squish")
    assert sm.switch_kind({"kind": "float", "parameter": "Boop"}, "bool") == {"kind": "bool"}
    assert sm.switch_kind(bone, "physbone") == {}


def test_vrcfurys_number_may_change():
    find = NameFinder().find
    assert find("Tail", {"Tail": 1}) == "Tail"
    assert find("VF12_Tail", {"VF12_Tail": 1, "VF14_Tail": 1}) == "VF12_Tail"
    assert find("VF12_Tail", {"Ear": 1, "VF14_Tail": 1}) == "VF14_Tail"
    assert find("Tail", {"Ear": 1, "VF14_Tail": 1}) == "VF14_Tail"
    assert find("VF12_Tail", {"Tail": 1}) == "Tail"
    # two of them: no telling which
    assert find("VF12_Tail", {"VF13_Tail": 1, "VF14_Tail": 1}) is None
    assert find("", {"": 1}) is None


def test_the_finder_notices_another_avatar():
    now = [0.0]
    f = NameFinder(clock=lambda: now[0])
    assert f.find("VF1_Tail", {"A": 1, "VF2_Tail": 1}) == "VF2_Tail"
    assert f.find("VF1_Tail", {"A": 1, "VF3_Tail": 1}) == "VF3_Tail"
    assert f.find("VF1_Tail", {"A": 1}) is None
    assert f.find("VF1_Tail", {"A": 1, "B": 1, "VF4_Tail": 1}) == "VF4_Tail"
    # as many parameters and the same first one: found at the next look
    assert f.find("VF1_Ear", {"A": 1, "B": 1, "VF4_Tail": 1}) is None
    another = {"A": 1, "B": 1, "VF5_Ear": 1}
    now[0] += NameFinder.LOOK_AGAIN_S + 0.1
    assert f.find("VF1_Ear", another) == "VF5_Ear"


def test_what_the_router_wakes_on():
    keys = sm.parameter_keys([{"sources": [source(), {"kind": "bool", "parameter": "VF3_Boop"},
                                           {"kind": "float", "parameter": ""}]}])
    assert keys == {"Tail_Stretch", "Tail_IsGrabbed", "Boop"}


# ---- one tick ----------------------------------------------------------------------

def level(s, params):
    read = sm.read_source(s, params, NameFinder())
    return None if read is None else sm.shape(s, read[1], read[2])


def test_a_stretch_plays_by_how_far_it_is_pulled():
    assert level(source(), PULLED) == 0.5
    assert level(source(level=50), PULLED) == 0.25
    assert level(source(gain=5), PULLED) == 1.0
    assert level(source(threshold=0.4, gain=2), PULLED) == pytest.approx(0.2)
    assert level(source(threshold=0.6), PULLED) == 0.0
    assert level(source(what="Squish"), PULLED) == 0.0


def test_only_while_grabbed():
    s = source(held_only=True)
    assert level(s, PULLED) == 0.5
    assert level(s, {**PULLED, "Tail_IsGrabbed": False}) == 0.0
    assert level(s, {"Tail_Stretch": 0.5}) == 0.0


def test_a_bool_and_a_grab_play_their_amount_while_on():
    boop = {"kind": "bool", "parameter": "Boop", "level": 40}
    assert level(boop, {"Boop": True}) == level(boop, {"Boop": 1}) == 0.4
    assert level(boop, {"Boop": False}) == 0.0
    assert level(source(what="IsGrabbed", level=70), PULLED) == 0.7


def test_a_source_the_avatar_doesnt_have_is_no_source():
    assert level(source(), {"Ear_Stretch": 1.0}) is None


@pytest.mark.parametrize("value", [float("nan"), float("inf"), "x", None, -3])
def test_garbage_from_osc_plays_nothing(value):
    assert level(source(), {"Tail_Stretch": value}) == 0.0


def test_touch_and_sources_add_up_or_the_strongest_plays():
    add = {"touch": 50, "mix": "add"}
    assert sm.mix(add, 1.0, [0.3]) == 0.8
    assert sm.mix(add, 1.0, [0.3, 0.4]) == 1.0
    assert sm.mix(add, 0.0, [0.3, 0.4]) == pytest.approx(0.7)
    top = {"touch": 50, "mix": "max"}
    assert sm.mix(top, 1.0, [0.3, 0.4]) == 0.5
    assert sm.mix(top, 0.0, [0.3, 0.4]) == 0.4
    assert sm.mix({"touch": 0, "mix": "add"}, 1.0, [0.0]) == 0.0


def test_only_the_mixers_dots_change():
    frame = body_map.empty_frame()
    frame["VestFront"] = (1.0,) * 20
    m = sm.clean_mixer({"points": ["VestFront/2", "HandL/0"], "sources": [{}]})
    out = sm.mix_frame(frame, [m], lambda _m: [0.25])
    assert out["VestFront"][2] == 0.75
    assert sum(out["VestFront"]) == 19.75
    assert out["HandL"] == (0.25, 0.0, 0.0)
    assert frame["VestFront"] == (1.0,) * 20         # not changed in place
    # nothing of it on this avatar: as if it weren't there
    assert sm.mix_frame(frame, [m], lambda _m: None) is frame


# ---- the offer -----------------------------------------------------------------------

def bone(*names):
    return {n + s: 0.0 for n in names for s in sm.BONE_SUFFIXES}


def test_the_chests_bones_by_side():
    names = bone("MPB_L", "MPB_R", "MPB_L_Collision", "MPB_L_Gravity", "MPB_R_Scale",
                 "Tail", "Ear_L")
    assert sm.chest_bones(names) == {"L": ["MPB_L"], "R": ["MPB_R"]}
    assert sm.chest_bones(bone("VF3_Breast Left", "BoobR", "Breast")) == {
        "L": ["VF3_Breast Left"], "R": ["BoobR"]}
    assert sm.chest_bones({"MPB_L_Stretch2": 1, "MPB_L_Squish1": 0}) == {}


def test_the_offer_is_the_same_sides_chest():
    left, right = sm.suggestions(bone("MPB_L", "MPB_R"), [])
    assert (left["label"], left["bones"]) == ("Left chest", ["MPB_L"])
    assert left["points"] == ["VestFront/2", "VestFront/3", "VestFront/6", "VestFront/7"]
    assert (right["label"], right["bones"]) == ("Right chest", ["MPB_R"])


def test_nothing_is_offered_twice():
    names = bone("MPB_L", "MPB_R")
    on_the_dot = [{"points": ["VestFront/2"], "sources": [{"parameter": "Ear"}]}]
    assert [o["label"] for o in sm.suggestions(names, on_the_dot)] == ["Right chest"]
    with_the_bone = [{"points": ["Head/0"], "sources": [{"parameter": "MPB_R"}]}]
    assert [o["label"] for o in sm.suggestions(names, with_the_bone)] == ["Left chest"]
    assert sm.suggestions({}, []) == []
