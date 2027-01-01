# suit_mixer.py
# A bHaptics dot can have a mixer: what plays it is then not only its own
# touch (the contact it reacts to by itself) but other avatar parameters
# too -- a PhysBone's stretch, a Float, a Bool -- each with its own amount.
# One mixer covers any number of dots (a breast is four of them) and each
# dot is in one mixer at most, so there is one place to tune a spot.
#
# Pure: no Qt, no threads, no I/O. SuitsRouter reads the sources and mixes
# once per tick, between the body frame (body_map.bhaptics_frame) and the
# dots sent to the suit (bhaptics_dots) -- so a part's strength, its Off and
# the sidebar's strength hold for a mixed dot like for any other.
# settings/suits.py stores them, the Suits page edits them.
#
# OWO never hears a mixer: it reads the contacts themselves. It is EMS, and
# a stretch tuned as a vibration must not turn into that by itself.
#
# A PhysBone with the Parameter `Tail` sends Tail_IsGrabbed, Tail_IsPosed,
# Tail_Angle, Tail_Stretch and Tail_Squish; a source names the bone and
# which of them it follows.
#
# Mixers are kept for every avatar, and not every avatar has the bones: one
# none of whose sources the worn avatar has is passed over, and its dots
# play their own touch as if it weren't there.

import re
import time
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

import body_map
from utilities import normalize_osc_value, strip_param_prefix
from zone_strength import truthy

MAX_MIXERS = 40
MAX_SOURCES = 8

KINDS = ("physbone", "float", "bool")
#: Which of a PhysBone's own parameters a source follows.
WHATS = ("Stretch", "Squish", "Angle", "IsGrabbed")
GRABBED = "IsGrabbed"
BONE_SUFFIXES = ("_IsGrabbed", "_IsPosed", "_Stretch", "_Squish", "_Angle")
#: How the touch and the sources come together: added up, or the strongest.
MIXES = ("add", "max")

# key: (lowest, highest, default)
RANGES = {
    # How much of the dot's own touch stays, in per cent. A bHaptics contact
    # is on or off, so a touched dot is already full: left at 100, a pull
    # would add nothing while the hand is there. Half leaves it room.
    "touch": (0, 100, 50),
    # A PhysBone's or a Float's shaping: below Starts at nothing, then
    # x Sensitivity. A little over 0, because a bone is rarely quite still.
    "threshold": (0.0, 1.0, 0.05),
    "gain": (0.1, 5.0, 1.0),
    # How much a source adds at most, in per cent.
    "level": (0, 100, 100),
}
WHOLE = frozenset({"touch", "level"})

Point = Tuple[str, int]


def clean_number(key: str, value: Any) -> float:
    """`value` inside `key`'s range; anything unreadable is its default."""
    lo, hi, default = RANGES[key]
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    f = max(lo, min(hi, f))
    return int(round(f)) if key in WHOLE else f


# ---- dots -------------------------------------------------------------------

def point_key(position: str, index: int) -> str:
    return f"{position}/{int(index)}"


def parse_point(key: Any) -> Optional[Point]:
    """"VestFront/5" -> ("VestFront", 5); None for no such dot."""
    if not isinstance(key, str):
        return None
    position, _, index = key.partition("/")
    if not index.isdecimal() or len(index) > 3:
        return None
    i = int(index)
    return (position, i) if i < body_map.NODE_COUNTS.get(position, 0) else None


def clean_points(value: Any, taken: Iterable[str] = ()) -> List[str]:
    """The dots of a mixer that exist and that no other mixer has, each
    once, in the body's order."""
    found = {p for p in map(parse_point, value if isinstance(value, (list, tuple)) else ())
             if p is not None}
    taken = set(taken)
    return [key for pos, n in body_map.POSITIONS for i in range(n)
            if (pos, i) in found and (key := point_key(pos, i)) not in taken]


def points_of(mixer: Mapping[str, Any]) -> List[Point]:
    return [p for p in map(parse_point, mixer.get("points") or ()) if p is not None]


def patch_of(position: str, index: int) -> Tuple[str, List[str]]:
    """The patch a dot is in -- "Left chest" and its four dots; a whole part
    where there is no smaller one (the head, the hands, the feet)."""
    for muscle, (pos, cells) in body_map.OWO_REGIONS.items():
        if pos == position and index in cells:
            return body_map.display_name(muscle), [point_key(pos, i) for i in cells]
    return (body_map.display_name(position),
            [point_key(position, i) for i in range(body_map.NODE_COUNTS.get(position, 0))])


def label_of(points: Sequence[str]) -> str:
    """A mixer's name, said from its dots: "Left chest", "Left chest · dot
    3", "Vest front · 6 dots", "Vest front + Left arm · 9 dots"."""
    parsed = [p for p in map(parse_point, points) if p is not None]
    if not parsed:
        return "No dots"
    name, patch = patch_of(*parsed[0])
    if set(points) <= set(patch):
        if len(parsed) == len(patch):
            return name
        if len(parsed) == 1:
            return f"{name} · dot {parsed[0][1] + 1}"
        return f"{name} · {len(parsed)} dots"
    positions = list(dict.fromkeys(pos for pos, _i in parsed))
    if len(positions) > 2:
        return f"{len(positions)} parts · {len(parsed)} dots"
    where = " + ".join(body_map.display_name(p) for p in positions)
    if len(parsed) == sum(body_map.NODE_COUNTS[p] for p in positions):
        return where
    return f"{where} · {len(parsed)} dots"


# ---- what is stored ------------------------------------------------------------

def _new_id(prefix: str, taken: Iterable[str]) -> str:
    taken, i = set(taken), 1
    while f"{prefix}{i}" in taken:
        i += 1
    return f"{prefix}{i}"


def _id(value: Any, prefix: str, taken: Iterable[str]) -> str:
    ok = isinstance(value, str) and 0 < len(value) <= 40 and value not in set(taken)
    return value if ok else _new_id(prefix, taken)


def clean_source(cfg: Any, taken: Iterable[str] = ()) -> Dict[str, Any]:
    """One source, every value inside its range; its `id` kept unless taken.
    `parameter` is a Float's or a Bool's name, or a PhysBone's own (without
    _Stretch and the like: `what` says which). Every kind's values are kept
    whichever it is, so switching back finds them as they were."""
    cfg = cfg if isinstance(cfg, dict) else {}
    kind = cfg.get("kind") if cfg.get("kind") in KINDS else "physbone"
    what = cfg.get("what") if cfg.get("what") in WHATS else WHATS[0]
    name = cfg.get("parameter")
    name = strip_param_prefix(name)[:200] if isinstance(name, str) else ""
    if kind == "physbone":
        name = bone_name(name)
    return {
        "id": _id(cfg.get("id"), "s", taken),
        "kind": kind,
        "parameter": name,
        "what": what,
        "held_only": bool(cfg.get("held_only", what == "Angle")),
        **{k: clean_number(k, cfg.get(k)) for k in ("threshold", "gain", "level")},
    }


def clean_mixer(cfg: Any, taken: Iterable[str] = (),
                taken_points: Iterable[str] = ()) -> Dict[str, Any]:
    cfg = cfg if isinstance(cfg, dict) else {}
    sources: List[Dict[str, Any]] = []
    raw = cfg.get("sources")
    for s in (raw if isinstance(raw, list) else [])[:MAX_SOURCES]:
        sources.append(clean_source(s, [x["id"] for x in sources]))
    return {
        "id": _id(cfg.get("id"), "m", taken),
        "points": clean_points(cfg.get("points"), taken_points),
        "touch": clean_number("touch", cfg.get("touch")),
        "mix": cfg.get("mix") if cfg.get("mix") in MIXES else MIXES[0],
        "sources": sources,
    }


def clean_mixers(value: Any) -> List[Dict[str, Any]]:
    """Every mixer that has a dot and a source: a dot is in the first mixer
    that names it, and one left with no dots or no sources isn't kept."""
    out: List[Dict[str, Any]] = []
    points: List[str] = []
    for cfg in value if isinstance(value, list) else []:
        m = clean_mixer(cfg, [x["id"] for x in out], points)
        if m["points"] and m["sources"]:
            out.append(m)
            points += m["points"]
        if len(out) >= MAX_MIXERS:
            break
    return out


# ---- parameter names -------------------------------------------------------------

_VF_PREFIX = re.compile(r"VF\d+_")


def bare(name: str) -> str:
    """A name without VRCFury's prefix: `VF12_Tail_Stretch` -> `Tail_Stretch`."""
    if not name.startswith("VF"):
        return name
    m = _VF_PREFIX.match(name)
    return name[m.end():] if m is not None else name


def bone_name(name: str) -> str:
    """A PhysBone's own name: what was picked, less the _Stretch,
    _IsGrabbed ... VRChat adds to it."""
    for suffix in BONE_SUFFIXES:
        if name.endswith(suffix) and len(name) > len(suffix):
            return name[:-len(suffix)]
    return name


def value_key(source: Mapping[str, Any]) -> str:
    """The avatar parameter a source's value comes from ("" for none yet)."""
    name = str(source.get("parameter") or "")
    if not name or source.get("kind") != "physbone":
        return name
    return f"{name}_{source.get('what') or WHATS[0]}"


def grabbed_key(source: Mapping[str, Any]) -> str:
    """A PhysBone source's grabbed state ("" for the other kinds)."""
    name = str(source.get("parameter") or "")
    return f"{name}_{GRABBED}" if name and source.get("kind") == "physbone" else ""


def parameter_keys(mixers: Iterable[Mapping[str, Any]]) -> frozenset:
    """Every avatar parameter these mixers read, without VRCFury's prefix --
    what the router wakes on."""
    return frozenset(bare(k) for m in mixers for s in m.get("sources") or ()
                     for k in (value_key(s), grabbed_key(s)) if k)


class NameFinder:
    """Finds a source's parameter among the avatar's. Normally that is the
    name itself. A parameter VRCFury renamed is `VF<n>_Name`, and its number
    can change with the next upload -- so a name that isn't there is looked
    for under another number, and taken when there is exactly one.

    Keeps the list it made of them for as long as the avatar looks the same:
    the router asks every tick. Two avatars can look the same by that, so a
    name it can't find is looked for afresh every LOOK_AGAIN_S."""

    LOOK_AGAIN_S = 2.0

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._made_at = 0.0
        self._sig: Any = None
        self._by_bare: Dict[str, List[str]] = {}

    def find(self, name: str, names: Any) -> Optional[str]:
        """`names`: the parameters there are (a dict or a set of them)."""
        if not name:
            return None
        if name in names:
            return name
        sig = (len(names), next(iter(names), None))
        found = self._by_bare.get(bare(name)) or ()
        if (sig != self._sig or any(k not in names for k in found)
                or not found and self._clock() - self._made_at > self.LOOK_AGAIN_S):
            self._sig, self._by_bare, self._made_at = sig, {}, self._clock()
            for key in names:
                b = bare(key)
                if b != key:
                    self._by_bare.setdefault(b, []).append(key)
            found = self._by_bare.get(bare(name)) or ()
        if len(found) == 1:
            return found[0]
        # renamed when it was picked, and not any more
        plain = bare(name)
        return plain if not found and plain != name and plain in names else None


def source_found(source: Mapping[str, Any], names: Any, finder: NameFinder) -> bool:
    return finder.find(value_key(source), names) is not None


def guess_source(name: str, names: Any = None, value: Any = None) -> Dict[str, Any]:
    """What a picked or typed parameter is, as a source's changes. `names`:
    the avatar's parameters, None when there is nothing to look in; `value`
    what it sends now. A PhysBone is told by its other states being there
    too, so a Float that just happens to end in _Angle stays a Float. A name
    the avatar doesn't have -- typed for another one -- is taken for a
    PhysBone: VRChat sends nothing under a bone's own name, so as a Float it
    would never play, on any avatar."""
    name = strip_param_prefix(name)
    bone = bone_name(name)
    suffix = name[len(bone):]
    there = name in (names or ()) or value is not None
    if suffix[1:] in WHATS:
        if not there or any(bone + s in (names or ()) for s in BONE_SUFFIXES if s != suffix):
            what = suffix[1:]
            return {"kind": "physbone", "parameter": bone, "what": what,
                    "held_only": what == "Angle"}
    elif not suffix and not there:
        return {"kind": "physbone", "parameter": name, "what": WHATS[0], "held_only": False}
    return {"kind": "bool" if isinstance(value, bool) else "float", "parameter": name}


def is_bone_of(name: str, names: Any) -> bool:
    """Is there a PhysBone called `name` on the avatar?"""
    return sum(name + s in names for s in BONE_SUFFIXES) >= 2


def switch_kind(source: Mapping[str, Any], kind: str) -> Dict[str, Any]:
    """The changes that make `source` another kind and still the same
    parameter: the PhysBone `Tail` following its Stretch is the Float
    `Tail_Stretch`, and the other way round."""
    was = source.get("kind")
    name = str(source.get("parameter") or "")
    out: Dict[str, Any] = {"kind": kind}
    if kind == was:
        return {}
    if was == "physbone":
        out["parameter"] = value_key(source)
    elif kind == "physbone":
        suffix = name[len(bone_name(name)):]
        out["parameter"] = bone_name(name)
        if suffix[1:] in WHATS:
            out["what"] = suffix[1:]
            out["held_only"] = suffix == "_Angle"
    return out


# ---- a mixer to start from: the breasts' PhysBones --------------------------------

_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_SIDES = {"l": "L", "left": "L", "r": "R", "right": "R"}
# Marshmallow PB calls a breast MPB_L / MPB_R; Kunikuni's are the nipples'.
_CHEST = frozenset({"mpb", "breast", "breasts", "boob", "boobs", "tit", "tits", "bust",
                    "oppai", "nipple", "nipples", "kunikuni"})
# Bones that work for another one (Marshmallow PB's MPB_L_Collision, ..._Gravity,
# ..._Scale): nobody pulls those.
_HELPERS = frozenset({"collision", "gravity", "scale", "contact", "contacts", "helper"})
CHEST_PATCH = {"L": "Pectoral_L", "R": "Pectoral_R"}
MAX_SUGGESTED = 2


def bones(names: Iterable[str]) -> List[str]:
    """Every PhysBone the avatar has a parameter for, by name."""
    names = set(names)
    return sorted({b for n in names if (b := bone_name(n)) != n and is_bone_of(b, names)})


def chest_bones(names: Iterable[str]) -> Dict[str, List[str]]:
    """The avatar's breast PhysBones per side ({"L": ["MPB_L"], "R": ...}),
    the plainest name first."""
    out: Dict[str, List[str]] = {}
    for bone in bones(names):
        words = [w.lower() for w in _WORDS.findall(bare(bone))]
        sides = {_SIDES[w] for w in words if w in _SIDES}
        if len(sides) == 1 and _CHEST & set(words) and not _HELPERS & set(words):
            out.setdefault(sides.pop(), []).append(bone)
    return {side: sorted(found, key=lambda b: (len(b), b))[:MAX_SUGGESTED]
            for side, found in sorted(out.items())}


def suggestions(names: Iterable[str], mixers: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Mixers to offer on this avatar: each breast's PhysBones on that side
    of the chest. None for a side with a mixer on it already, or whose bones
    one uses."""
    taken = {p for m in mixers for p in m.get("points") or ()}
    used = {bare(str(s.get("parameter") or "")) for m in mixers for s in m.get("sources") or ()}
    out = []
    for side, found in chest_bones(names).items():
        pos, cells = body_map.OWO_REGIONS[CHEST_PATCH[side]]
        points = [point_key(pos, i) for i in cells]
        if taken & set(points) or used & {bare(b) for b in found}:
            continue
        out.append({"label": label_of(points), "points": points, "bones": found})
    return out


# ---- every tick -----------------------------------------------------------------

def unit(value: Any) -> float:
    """A parameter as 0..1, whatever VRChat sends it as."""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    return normalize_osc_value(value)


def read_source(source: Mapping[str, Any], params: Mapping[str, Any],
                finder: NameFinder) -> Optional[Tuple[str, float, bool]]:
    """(the parameter it was found under, its raw 0..1 value, whether its
    PhysBone is held right now), or None when the avatar doesn't have it."""
    key = finder.find(value_key(source), params)
    if key is None:
        return None
    held = False
    grabbed = grabbed_key(source)
    if grabbed:
        k = finder.find(grabbed, params)
        held = k is not None and truthy(params.get(k))
    value = params.get(key)
    if is_switch(source):
        return key, (1.0 if truthy(value) else 0.0), held
    return key, unit(value), held


def is_switch(source: Mapping[str, Any]) -> bool:
    """On or off: a Bool, or a PhysBone followed by being grabbed."""
    return (source.get("kind") == "bool"
            or (source.get("kind") == "physbone" and source.get("what") == GRABBED))


def shape(source: Mapping[str, Any], value: float, held: bool) -> float:
    """What a source adds (0..1) at `value`."""
    level = clean_number("level", source.get("level")) / 100.0
    if is_switch(source):
        return level if value > 0.0 else 0.0
    if source.get("kind") == "physbone" and source.get("held_only") and not held:
        return 0.0
    over = value - clean_number("threshold", source.get("threshold"))
    return max(0.0, min(1.0, over * clean_number("gain", source.get("gain")))) * level


def mix(mixer: Mapping[str, Any], touch: float, levels: Sequence[float]) -> float:
    """A dot's level (0..1): its own touch times Touch, and the sources."""
    own = max(0.0, min(1.0, touch)) * clean_number("touch", mixer.get("touch")) / 100.0
    if mixer.get("mix") == "max":
        return max([own, *levels])
    return min(1.0, own + sum(levels))


def mix_frame(frame: body_map.Frame, mixers: Iterable[Mapping[str, Any]],
              levels_of: Callable[[Mapping[str, Any]], Optional[Sequence[float]]],
              ) -> body_map.Frame:
    """The body frame with every mixer's dots mixed. `levels_of(mixer)`: what
    each of its sources adds, None when the avatar has none of them -- its
    dots then keep their own touch."""
    out: Dict[str, List[float]] = {}
    for m in mixers:
        levels = levels_of(m)
        if levels is None:
            continue
        for pos, i in points_of(m):
            row = out.get(pos)
            if row is None:
                row = out[pos] = list(frame.get(pos) or (0.0,) * body_map.NODE_COUNTS[pos])
            if i < len(row):
                row[i] = mix(m, row[i], levels)
    if not out:
        return frame
    return {**frame, **{pos: tuple(row) for pos, row in out.items()}}
