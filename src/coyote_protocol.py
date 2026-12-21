# coyote_protocol.py
# The DG-Lab Coyote 3.0's Bluetooth frames, as pure functions: no I/O, no
# bleak, nothing but bytes -- so the layout is tested on its own and a
# protocol change touches this file alone. Written from DG-Lab's published
# V3 protocol (github.com/dungeonlab-open/dglab-bluetooth-protocol,
# coyote/v3); every rule quoted below is that document's.
#
# GATT (16-bit UUIDs on the Bluetooth base UUID):
#   service 0x180C   write 0x150A (every command)   notify 0x150B (B1)
#   service 0x180A   read / notify 0x1500 (battery, one byte)
# The device advertises as "47L121000".
#
# B0 (20 bytes, one every 100 ms; both channels in one frame):
#   [0]      0xB0
#   [1]      sequence number (high 4 bits) | channel A's mode (2 bits) |
#            channel B's mode (2 bits)
#   [2] [3]  channel A / B strength setting (0-200)
#   [4:8]    channel A's four pulse periods      (10-240, see period_byte)
#   [8:12]   channel A's four pulse intensities  (0-100)
#   [12:16]  channel B's four pulse periods
#   [16:20]  channel B's four pulse intensities
# Each period / intensity pair is 25 ms of output; four make the 100 ms.
#
# A channel's strength is the device's own state (the wheel changes it
# too); the mode says what the setting does to it: 00 leaves it alone, 01
# adds, 10 subtracts, 11 sets it. A strength setting past 200 counts as 0.
# One out-of-range period or intensity makes the device drop all four pairs
# of that channel, so everything here is clamped before it is packed.
#
# A non-zero sequence number asks for a B1 with the same number; the next
# strength change has to wait for it. Sequence 0 asks for nothing, and a B1
# carrying 0 is a change that wasn't ours -- the wheel.
#
# BF (7 bytes): the two soft strength limits and the two balance pairs. The
# device keeps all of it across power cycles and the limit caps the wheel
# too. It answers nothing, and has to be written after every reconnection.
# A limit past 200 leaves the stored one as it is (KEEP_LIMIT).

from typing import List, Optional, Sequence, Tuple

DEVICE_NAME = "47L121000"

#: What to do when a Coyote can't be found although it is on. Coyote 3.0
#: firmware updated by the DG-Lab 4.x app starts in a "privacy broadcast"
#: that leaves its name out of the advertisement, so nothing that looks for
#: 47L121000 sees it (dglab-bluetooth-protocol issues #48 and #50). DG-Lab's
#: way back to "public broadcast": the wheels, turned down together and held.
HIDDEN_NAME_HINT = ("Is it hiding its name? After switching it on, turn both wheels "
                    "down together (turn, don't press) and hold until the light "
                    "changes.")

_BASE = "0000{:04x}-0000-1000-8000-00805f9b34fb"
SERVICE_UUID = _BASE.format(0x180C)
WRITE_UUID = _BASE.format(0x150A)
NOTIFY_UUID = _BASE.format(0x150B)
BATTERY_SERVICE_UUID = _BASE.format(0x180A)
BATTERY_UUID = _BASE.format(0x1500)

# What a strength setting does (two bits per channel).
MODE_KEEP = 0b00
MODE_ADD = 0b01
MODE_SUBTRACT = 0b10
MODE_SET = 0b11

STRENGTH_MAX = 200
PERIOD_MIN, PERIOD_MAX = 10, 240        # the byte on the wire
PERIOD_MS_MIN, PERIOD_MS_MAX = 10, 1000  # what it stands for
INTENSITY_MAX = 100
BALANCE_MAX = 255
#: A soft limit the device ignores, keeping the one it has stored.
KEEP_LIMIT = 0xFF

FRAME_S = 0.1          # one B0
SLICE_S = 0.025        # one of its four pairs
SLICES = 4

#: Four pairs of nothing: a valid period with no intensity.
SILENT = ((PERIOD_MIN,) * SLICES, (0,) * SLICES)


def _int(value, default: int = 0) -> int:
    try:
        f = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return int(round(f))


def _clamp(value, lo: int, hi: int) -> int:
    return max(lo, min(hi, _int(value, lo)))


def period_byte(period_ms) -> int:
    """A pulse period in milliseconds (10-1000, so 100 Hz down to 1 Hz) as
    the byte the device takes. The document's own compression: exact up to
    100 ms, steps of 5 ms up to 600, of 10 ms up to 1000."""
    ms = _clamp(period_ms, PERIOD_MS_MIN, PERIOD_MS_MAX)
    if ms <= 100:
        return ms
    if ms <= 600:
        return (ms - 100) // 5 + 100
    return (ms - 600) // 10 + 200


def period_ms(byte) -> int:
    """The period a wire byte stands for (period_byte's inverse)."""
    b = _clamp(byte, PERIOD_MIN, PERIOD_MAX)
    if b <= 100:
        return b
    if b <= 200:
        return (b - 100) * 5 + 100
    return (b - 200) * 10 + 600


def period_from_hz(hz) -> int:
    """Pulses per second (1-100) as a period in milliseconds."""
    try:
        f = float(hz)
    except (TypeError, ValueError):
        return PERIOD_MS_MIN
    if not f > 0 or f != f:
        return PERIOD_MS_MAX
    return max(PERIOD_MS_MIN, min(PERIOD_MS_MAX, int(round(1000.0 / f))))


def _four(values, lo: int, hi: int) -> List[int]:
    """Exactly four clamped bytes: one number fills all four, a short
    sequence repeats its last, a long one is cut."""
    if isinstance(values, (int, float)):
        values = (values,) * SLICES
    vals = [_clamp(v, lo, hi) for v in list(values)[:SLICES]]
    while len(vals) < SLICES:
        vals.append(vals[-1] if vals else lo)
    return vals


def encode_b0(seq: int, mode_a: int, mode_b: int,
              strength_a, strength_b,
              periods_a, intensities_a,
              periods_b, intensities_b) -> bytes:
    """The 20-byte B0 frame. Periods are wire bytes (period_byte). Every
    value is clamped into its range, so the device never drops a channel
    over a bad one."""
    out = bytearray(20)
    out[0] = 0xB0
    out[1] = ((int(seq) & 0x0F) << 4) | ((int(mode_a) & 0b11) << 2) | (int(mode_b) & 0b11)
    out[2] = _clamp(strength_a, 0, STRENGTH_MAX)
    out[3] = _clamp(strength_b, 0, STRENGTH_MAX)
    out[4:8] = bytes(_four(periods_a, PERIOD_MIN, PERIOD_MAX))
    out[8:12] = bytes(_four(intensities_a, 0, INTENSITY_MAX))
    out[12:16] = bytes(_four(periods_b, PERIOD_MIN, PERIOD_MAX))
    out[16:20] = bytes(_four(intensities_b, 0, INTENSITY_MAX))
    return bytes(out)


def encode_bf(limit_a, limit_b,
              frequency_balance_a=160, frequency_balance_b=160,
              intensity_balance_a=0, intensity_balance_b=0) -> bytes:
    """The 7-byte BF frame: soft strength limits (0-200; None keeps the one
    the device has stored) and the two balance pairs (0-255)."""
    def limit(v) -> int:
        return KEEP_LIMIT if v is None else _clamp(v, 0, STRENGTH_MAX)
    return bytes([
        0xBF, limit(limit_a), limit(limit_b),
        _clamp(frequency_balance_a, 0, BALANCE_MAX),
        _clamp(frequency_balance_b, 0, BALANCE_MAX),
        _clamp(intensity_balance_a, 0, BALANCE_MAX),
        _clamp(intensity_balance_b, 0, BALANCE_MAX),
    ])


def decode_b1(data) -> Optional[Tuple[int, int, int]]:
    """A B1 notification -> (sequence, strength A, strength B), or None for
    anything else. Sequence 0: the strength changed, and not by our B0."""
    try:
        data = bytes(data)
    except (TypeError, ValueError):
        return None
    if len(data) < 4 or data[0] != 0xB1:
        return None
    return (data[1] & 0x0F,
            min(STRENGTH_MAX, data[2]), min(STRENGTH_MAX, data[3]))


def silent_b0(seq: int = 0, mode_a: int = MODE_KEEP, mode_b: int = MODE_KEEP,
              strength_a=0, strength_b=0) -> bytes:
    """A B0 that plays nothing on either channel."""
    return encode_b0(seq, mode_a, mode_b, strength_a, strength_b,
                     SILENT[0], SILENT[1], SILENT[0], SILENT[1])


def describe(frame: Sequence[int]) -> str:
    """A frame in words, for the probe's log."""
    data = bytes(frame)
    if len(data) == 20 and data[0] == 0xB0:
        modes = {MODE_KEEP: "keep", MODE_ADD: "add", MODE_SUBTRACT: "sub", MODE_SET: "set"}
        return (f"B0 seq={data[1] >> 4} A:{modes[(data[1] >> 2) & 3]} {data[2]} "
                f"B:{modes[data[1] & 3]} {data[3]} "
                f"A={list(data[4:8])}x{list(data[8:12])} "
                f"B={list(data[12:16])}x{list(data[16:20])}")
    if len(data) == 7 and data[0] == 0xBF:
        return (f"BF limits {data[1]}/{data[2]} frequency balance {data[3]}/{data[4]} "
                f"intensity balance {data[5]}/{data[6]}")
    b1 = decode_b1(data)
    if b1 is not None:
        return f"B1 seq={b1[0]} A={b1[1]} B={b1[2]}"
    return data.hex()
