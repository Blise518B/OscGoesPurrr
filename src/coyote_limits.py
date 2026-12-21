"""The Coyote's limits in one table: the ceilings no setting can pass, and
every value's lowest, highest and default. The engine clamps to it on every
frame, the settings store keeps values inside it, and the Coyote page offers
exactly its range -- so the three never disagree (pishock_limits.py's way).
"""

#: How many Coyotes at once. Each is a slot, 1 and 2 on the page.
SLOTS = 2
CHANNELS = ("A", "B")

#: The device's own top strength; nothing is ever asked past it.
ABS_MAX_STRENGTH = 200

# key: (lowest, highest, default)
RANGES = {
    # The soft strength limit written to the device (it caps the wheel too).
    # It starts at the device's full range and nothing asks to raise it:
    # no limit from OGP unless the user sets one (Blise's call, 2026-12-21:
    # "if the user wants to, they can make it ... fully at full strength").
    "limit": (0, ABS_MAX_STRENGTH, ABS_MAX_STRENGTH),
    # Seconds for a channel's output to climb from nothing to full. Falling
    # is always at once.
    "rise_s": (0.2, 5.0, 1.0),
    # Pulses per second.
    "hz": (1, 100, 100),
    # The device's two balance values (it keeps them across power cycles).
    "frequency_balance": (0, 255, 160),
    "intensity_balance": (0, 255, 0),
    # A Float parameter's shaping (a contact's closeness, a PhysBone's
    # stretch, a radial): below Starts at nothing, then x Sensitivity.
    "threshold": (0.0, 1.0, 0.0),
    "gain": (0.0, 5.0, 1.0),
    # A Bool parameter (a contact that is touched or not, a toggle): how
    # much plays while it is on, in per cent, and how long a Pulse lasts.
    "level": (0, 100, 100),
    "burst_s": (0.1, 10.0, 1.0),
}
WHOLE = frozenset({"limit", "hz", "frequency_balance", "intensity_balance", "level"})

#: What plays a channel: up to this many avatar parameters, the strongest
#: wins (Blise's ask, 2026-12-21: "you should be able to add more
#: parameters than one").
MAX_SOURCES = 8
#: Each is a Float (0..1, shaped by Starts at and Sensitivity) or a Bool
#: (on or off, playing its Intensity while on, or a Pulse each time it
#: comes on).
KINDS = ("float", "bool")
BOOL_MODES = ("hold", "burst")

#: The page's own strength change climbs at most this much per answered
#: frame (about 50 a second); going down is one step.
STRENGTH_STEP_UP = 5
#: How long a strength change waits for the device's answer before it is
#: taken as done.
ACK_WAIT_S = 0.5
#: A level the router hasn't sent again for this long plays nothing.
LEVEL_TTL_S = 0.35
#: Feel it plays this long at most.
TEST_MAX_S = 10.0


def default(key: str):
    return RANGES[key][2]


def clean(key: str, value, fallback=None):
    """`value` inside `key`'s range (a whole number where the key is one);
    anything unreadable becomes `fallback`, or the key's default."""
    lo, hi, dflt = RANGES[key]
    if fallback is None:
        fallback = dflt
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        f = float(fallback)
    if f != f or f in (float("inf"), float("-inf")):
        f = float(fallback)
    f = max(lo, min(hi, f))
    return int(round(f)) if key in WHOLE else f
