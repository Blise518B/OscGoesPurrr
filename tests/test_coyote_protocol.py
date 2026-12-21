"""The Coyote 3.0's frames, byte for byte against DG-Lab's published V3
protocol document (its own examples are the fixtures)."""

import pytest

import coyote_protocol as proto
from coyote_protocol import (MODE_ADD, MODE_KEEP, MODE_SET, MODE_SUBTRACT, decode_b1,
                             encode_b0, encode_bf, period_byte, period_from_hz, period_ms)


def hexed(frame: bytes) -> str:
    return frame.hex().upper()


class TestB0:
    def test_the_documents_first_example(self):
        # "Continuous Pulse Output on A, Without Changing Channel Intensity"
        frame = encode_b0(0, MODE_KEEP, MODE_KEEP, 0, 0,
                          [10, 10, 10, 10], [0, 10, 20, 30],
                          [10, 10, 10, 10], [0, 0, 0, 0])
        assert hexed(frame) == "B00000000A0A0A0A000A141E0A0A0A0A00000000"

    def test_sequence_and_modes_share_the_second_byte(self):
        # the document's step 4: sequence 1, channel A adds 10 -> 0x14
        frame = encode_b0(1, MODE_ADD, MODE_KEEP, 10, 0,
                          [40, 60, 80, 100], [100, 90, 90, 90], 10, 0)
        assert frame[1] == 0x14
        assert frame[2] == 10 and frame[3] == 0
        assert list(frame[4:8]) == [40, 60, 80, 100]
        assert list(frame[8:12]) == [100, 90, 90, 90]

    @pytest.mark.parametrize("a, b, byte", [
        (MODE_KEEP, MODE_KEEP, 0b0000), (MODE_ADD, MODE_KEEP, 0b0100),
        (MODE_KEEP, MODE_SUBTRACT, 0b0010), (MODE_KEEP, MODE_SET, 0b0011),
        (MODE_ADD, MODE_SUBTRACT, 0b0110), (MODE_SET, MODE_ADD, 0b1101),
    ])
    def test_channel_a_takes_the_upper_two_mode_bits(self, a, b, byte):
        assert encode_b0(0, a, b, 5, 8, 10, 0, 10, 0)[1] == byte

    def test_always_twenty_bytes(self):
        assert len(encode_b0(15, 3, 3, 200, 200, 240, 100, 240, 100)) == 20

    def test_a_strength_never_passes_200(self):
        # past 200 the device would read it as 0 -- or, added, as nothing
        frame = encode_b0(1, MODE_SET, MODE_SET, 999, -5, 10, 0, 10, 0)
        assert frame[2] == 200 and frame[3] == 0

    def test_no_value_ever_leaves_its_range(self):
        # one bad period or intensity and the device drops the channel
        frame = encode_b0(0, 0, 0, 0, 0, [0, 5, 300, 240], [-1, 101, 500, 100],
                          float("nan"), float("inf"))
        assert list(frame[4:8]) == [10, 10, 240, 240]
        assert list(frame[8:12]) == [0, 100, 100, 100]
        assert list(frame[12:16]) == [10] * 4
        assert list(frame[16:20]) == [0] * 4

    def test_one_number_fills_all_four_and_a_short_list_repeats_its_last(self):
        frame = encode_b0(0, 0, 0, 0, 0, 20, [10, 20], 30, [])
        assert list(frame[4:8]) == [20] * 4
        assert list(frame[8:12]) == [10, 20, 20, 20]
        assert list(frame[16:20]) == [0] * 4

    def test_the_sequence_number_keeps_four_bits(self):
        assert encode_b0(17, 0, 0, 0, 0, 10, 0, 10, 0)[1] >> 4 == 1

    def test_silent_plays_nothing(self):
        frame = proto.silent_b0(3, MODE_SET, MODE_SET, 0, 0)
        assert frame[1] == 0x3F and frame[2] == frame[3] == 0
        assert list(frame[8:12]) == [0] * 4 and list(frame[16:20]) == [0] * 4
        assert all(10 <= p <= 240 for p in frame[4:8])      # still a valid frame


class TestPeriod:
    @pytest.mark.parametrize("ms, byte", [
        (10, 10), (100, 100), (101, 100), (105, 101), (600, 200),
        (610, 201), (1000, 240), (5, 10), (5000, 240)])
    def test_the_documents_compression(self, ms, byte):
        assert period_byte(ms) == byte

    @pytest.mark.parametrize("byte", [10, 50, 100, 101, 150, 200, 201, 240])
    def test_round_trip(self, byte):
        assert period_byte(period_ms(byte)) == byte

    def test_hz(self):
        assert period_from_hz(100) == 10
        assert period_from_hz(10) == 100
        assert period_from_hz(1) == 1000
        assert period_from_hz(1000) == 10         # nothing faster than 100 a second
        assert period_from_hz(0) == 1000
        assert period_from_hz("x") == 10


class TestBF:
    def test_layout(self):
        assert encode_bf(150, 30, 160, 161, 0, 7) == bytes([0xBF, 150, 30, 160, 161, 0, 7])

    def test_limits_are_capped_and_none_keeps_the_devices_own(self):
        frame = encode_bf(999, None)
        assert frame[1] == 200
        assert frame[2] > 200                     # out of range: left as stored

    def test_balance_stays_a_byte(self):
        frame = encode_bf(0, 0, 999, -1, 256, "x")
        assert list(frame[3:]) == [255, 0, 255, 0]


class TestB1:
    def test_decodes(self):
        assert decode_b1(bytes([0xB1, 1, 25, 0])) == (1, 25, 0)
        assert decode_b1(bytearray([0xB1, 0, 11, 200, 9, 9])) == (0, 11, 200)

    @pytest.mark.parametrize("data", [b"", b"\xb1\x01\x02", b"\xb0\x01\x02\x03", None, 5])
    def test_anything_else_is_none(self, data):
        assert decode_b1(data) is None

    def test_describe_never_raises(self):
        for frame in (proto.silent_b0(), encode_bf(1, 2), bytes([0xB1, 0, 1, 2]), b"\x00"):
            assert proto.describe(frame)
