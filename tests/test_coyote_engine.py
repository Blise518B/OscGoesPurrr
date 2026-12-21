"""CoyoteEngine against a fake radio: what reaches a Coyote, and when.

Pinned here, because it is e-stim and the engine is the last gate: only a
Coyote the caller put in a slot is ever connected; the limit is written
before any output frame; every connection zeroes the strength and plays
nothing until the device *says* 0 -- an answer that never comes is never
taken as given; contacts only move the pulse intensity; rising is slow and
falling at once; a level not sent again plays nothing; the page's strength
climbs in steps and waits for each answer; the wheel wins; Stop silences
and forces the strength to 0 whatever the engine believed; letting go
zeroes first, every device at once, and no hung write or disconnect holds
another device up."""

import asyncio
import time

import pytest

import coyote_limits as limits
import coyote_protocol as proto
from coyote_ble import Found
from coyote_engine import CoyoteEngine

ADDR1 = "AA:00:00:00:00:01"
ADDR2 = "AA:00:00:00:00:02"


class FakeLink:
    def __init__(self, found, on_lost, on_notify):
        self.address = found.address
        self.name = found.name
        self.writes = []
        self.closed = False
        self.fail = False
        self.hang = False               # a write that never returns
        self.cancel_writes = False      # writes end as Windows gives up
        self.write_delay = 0.0
        self.close_delay = 0.0
        self.battery = 77
        self.on_lost = on_lost
        self.on_notify = on_notify
        # the fake device's own state
        self.strength = [40, 40]        # left over from an earlier session
        self.answer = True              # sends B1
        self.obey = True                # takes a strength setting

    @property
    def is_connected(self):
        return not self.closed

    async def write(self, data):
        if self.fail:
            raise OSError("radio gone")
        if self.hang:
            await asyncio.sleep(3600)
        if self.cancel_writes:
            raise asyncio.CancelledError()
        if self.write_delay:
            await asyncio.sleep(self.write_delay)
        data = bytes(data)
        self.writes.append(data)
        if data[0] == 0xB0:
            seq = data[1] >> 4
            before = list(self.strength)
            for i, shift in ((0, 2), (1, 0)):
                if self.obey and (data[1] >> shift) & 3 == proto.MODE_SET:
                    self.strength[i] = data[2 + i]
            if self.answer and (seq or before != self.strength):
                self.on_notify(bytes([0xB1, seq, *self.strength]))

    async def read_battery(self):
        return self.battery

    async def close(self):
        if self.close_delay:
            await asyncio.sleep(self.close_delay)
        self.closed = True

    def wheel(self, channel, value):
        self.strength[channel] = value
        self.on_notify(bytes([0xB1, 0, *self.strength]))

    def b0(self):
        return [w for w in self.writes if w[0] == 0xB0]

    def bf(self):
        return [w for w in self.writes if w[0] == 0xBF]


class FakeRadio:
    available = True
    unavailable_reason = ""

    def __init__(self, addresses=(ADDR1,)):
        self.found = [Found(a, proto.DEVICE_NAME, None, -50 - i)
                      for i, a in enumerate(addresses)]
        self.links = {}
        self.all_links = []
        self.scans = 0
        self.fail_bf = False
        self.write_delay = 0.0
        # how the next device behaves from its very first frame
        self.answer = True
        self.obey = True
        self.open_delay = 0.0           # the connect itself takes this long
        self.cancel_opens = 0           # this many connects end as Windows gives up
        # addresses that advertise without their name (privacy broadcast)
        self.hidden = set()
        self.asked_known = []           # what each scan was told to look for

    async def discover(self, timeout, known=()):
        """What the real radio reports (coyote_ble.is_coyote): a named
        Coyote, or a hidden one whose address a slot holds."""
        from coyote_ble import is_coyote
        self.scans += 1
        known = list(known)
        self.asked_known.append(known)
        out = []
        for f in self.found:
            name = "" if f.address in self.hidden else f.name
            if is_coyote(name, f.address, known):
                out.append(Found(f.address, name, f.handle, f.rssi))
        return out

    async def open(self, found, on_lost, on_notify):
        if self.cancel_opens:
            self.cancel_opens -= 1
            raise asyncio.CancelledError()      # bleak's WinRT backend does this
        if self.open_delay:
            await asyncio.sleep(self.open_delay)
        link = FakeLink(found, on_lost, on_notify)
        link.fail = self.fail_bf
        link.write_delay = self.write_delay
        link.answer, link.obey = self.answer, self.obey
        self.links[found.address] = link
        self.all_links.append(link)
        return link


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def wait_until(pred, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.005)
    return pred()


def bound(addresses):
    """Settings that put each address in a slot, in order."""
    return [{"address": a} for a in addresses[:limits.SLOTS]]


def make(addresses=(ADDR1,), bind=True):
    radio = FakeRadio(addresses)
    clock = Clock()
    radio.logs = []
    eng = CoyoteEngine(radio_factory=lambda: radio, clock=clock, beat=False,
                       log=radio.logs.append)
    if bind:
        eng.configure(bound(addresses))
    return eng, radio, clock


def beat(eng, link, clock, n=1, dt=0.1):
    """n frames, each on its own beat."""
    for _ in range(n):
        count = len(link.b0())
        clock.t += dt
        eng.tick()
        assert wait_until(lambda: len(link.b0()) > count)
    return link.b0()[-1]


def intensities(frame):
    return list(frame[8:12]), list(frame[16:20])


def modes(frame):
    return (frame[1] >> 2) & 3, frame[1] & 3


def is_zeroing(frame):
    return (modes(frame) == (proto.MODE_SET, proto.MODE_SET)
            and frame[2] == frame[3] == 0 and frame[1] >> 4 != 0)


@pytest.fixture
def rig():
    eng, radio, clock = make()
    eng.connect()
    assert wait_until(lambda: eng.is_connected)
    link = radio.links[ADDR1]
    assert wait_until(lambda: link.b0())
    yield eng, radio, link, clock
    eng.stop()


def channel(eng, slot=0, name="A"):
    return eng.status_snapshot()["slots"][slot]["channels"][name]


def settled(eng, slot=0):
    """The device has said both strengths are 0."""
    return wait_until(lambda: channel(eng, slot, "A")["strength"] == 0
                      and channel(eng, slot, "B")["strength"] == 0
                      and not channel(eng, slot, "A")["zeroing"]
                      and not channel(eng, slot, "B")["zeroing"])


# ---- which Coyote ------------------------------------------------------

def test_a_coyote_nobody_picked_is_never_connected():
    eng, radio, _clock = make(bind=False)
    try:
        eng.connect()
        assert wait_until(lambda: radio.scans >= 1
                          and not eng.status_snapshot()["scanning"])
        time.sleep(0.05)
        assert radio.links == {} and not eng.is_connected
        seen = eng.status_snapshot()["seen"]
        assert [(d["address"], d["slot"]) for d in seen] == [(ADDR1, None)]
        assert radio.scans == 1                   # ...and it doesn't keep looking
    finally:
        eng.stop()


def test_only_the_slots_own_are_connected_the_other_is_listed():
    eng, radio, _clock = make((ADDR2, ADDR1), bind=False)     # ADDR2 is nearer
    try:
        eng.configure([{"address": ADDR1}, {}])
        eng.connect()
        assert wait_until(lambda: eng.connected_slots() == {0})
        time.sleep(0.05)
        assert list(radio.links) == [ADDR1]
        seen = eng.status_snapshot()["seen"]
        assert [(d["address"], d["slot"]) for d in seen] == [(ADDR2, None), (ADDR1, 0)]
    finally:
        eng.stop()


def test_a_coyote_put_in_a_slot_is_connected_there():
    eng, radio, _clock = make((ADDR1, ADDR2), bind=False)
    try:
        eng.connect()
        assert wait_until(lambda: len(eng.status_snapshot()["seen"]) == 2)
        eng.configure([{}, {"address": ADDR2}])   # the user's pick
        eng.connect()
        assert wait_until(lambda: eng.connected_slots() == {1})
        assert list(radio.links) == [ADDR2]
    finally:
        eng.stop()


def test_a_known_coyote_hiding_its_name_is_still_connected():
    """Firmware from the DG-Lab 4.x app can leave the name out; a Coyote seen
    on 2026-12-16 did so after a few reconnections. The slot's own address
    still finds it."""
    eng, radio, _clock = make((ADDR1, ADDR2), bind=False)
    radio.hidden = {ADDR1, ADDR2}
    try:
        eng.configure([{"address": ADDR1}, {}])
        eng.connect()
        assert wait_until(lambda: eng.connected_slots() == {0})
        assert radio.asked_known[-1] == [ADDR1]   # the slots' own were asked for
        time.sleep(0.05)
        seen = eng.status_snapshot()["seen"]
        # the other one hides its name and nobody picked it: not even listed
        assert [d["address"] for d in seen] == [ADDR1]
        assert ADDR2 not in radio.links
    finally:
        eng.stop()


def test_two_coyotes_hiding_their_names_both_connect():
    eng, radio, _clock = make((ADDR1, ADDR2))
    radio.hidden = {ADDR1, ADDR2}
    try:
        eng.connect()
        assert wait_until(lambda: eng.connected_slots() == {0, 1})
        assert sorted(radio.asked_known[-1]) == sorted([ADDR1, ADDR2])
    finally:
        eng.stop()


def test_nothing_found_says_how_to_show_the_name():
    eng, radio, _clock = make(bind=False)
    radio.found = []
    try:
        eng.connect()
        assert wait_until(lambda: "wheels" in eng.status_snapshot()["error"])
        assert proto.HIDDEN_NAME_HINT in eng.status_snapshot()["error"]
    finally:
        eng.stop()


# ---- connecting --------------------------------------------------------

def test_the_limit_is_written_before_any_frame(rig):
    _eng, _radio, link, _clock = rig
    # no limit of OGP's own: the device's full 200 (Blise's call, 2026-12-21)
    assert link.writes[0] == proto.encode_bf(200, 200, 160, 160, 0, 0)
    assert link.writes[1][0] == 0xB0


def test_a_connection_starts_by_zeroing_the_strength(rig):
    eng, _radio, link, _clock = rig
    first = link.b0()[0]
    assert is_zeroing(first)
    assert intensities(first) == ([0] * 4, [0] * 4)
    assert settled(eng)
    assert link.strength == [0, 0]
    assert eng.status_snapshot()["slots"][0]["feedback"] is True


def test_an_answer_that_never_comes_is_never_taken_as_given():
    eng, radio, clock = make()
    radio.answer = False                          # a device that never answers
    radio.obey = False                            # ...and stays at 40
    try:
        eng.connect()
        assert wait_until(lambda: ADDR1 in radio.links)
        link = radio.links[ADDR1]
        assert wait_until(lambda: link.b0())
        for _ in range(30):                       # three seconds of full contact
            eng.set_levels(0, 1.0, 1.0)
            frame = beat(eng, link, clock)
            assert intensities(frame) == ([0] * 4, [0] * 4)
        assert channel(eng)["zeroing"] is True
        assert channel(eng)["strength"] is None   # nothing was assumed
        assert eng.status_snapshot()["slots"][0]["feedback"] is False
        # it keeps asking for 0, one question at a time, and asks nothing else
        asks = [f for f in link.b0() if is_zeroing(f)]
        assert len(asks) >= 4
        assert all(f[1] >> 4 == 0 or is_zeroing(f) for f in link.b0())
        # Feel it and the slider are refused meanwhile -- not kept for later
        assert eng.test(0, "A", True) is False
        assert eng.set_strength(0, "A", 20) is False
        frame = beat(eng, link, clock, 3)
        assert intensities(frame) == ([0] * 4, [0] * 4)
        assert max(f[2] for f in link.b0()) == 0
        # ...and when the device does say 0, minutes later, nothing fires by
        # itself: no climb to 20, no Feel it
        link.answer = link.obey = True
        clock.t += 120.0
        beat(eng, link, clock)
        assert wait_until(lambda: channel(eng)["zeroing"] is False)
        assert channel(eng)["strength"] == 0
        for _ in range(8):
            frame = beat(eng, link, clock)
            assert intensities(frame) == ([0] * 4, [0] * 4)
            assert modes(frame) == (proto.MODE_KEEP, proto.MODE_KEEP)
        assert link.strength == [0, 0] and channel(eng)["want"] is None
        assert eng.live()[0]["A"]["testing"] is False
        # now that it has answered, both work
        assert eng.test(0, "A", True) is True
        assert eng.set_strength(0, "A", 20) is True
    finally:
        eng.stop()


def test_a_device_that_answers_but_stays_up_never_plays():
    eng, radio, clock = make()
    radio.obey = False                            # answers "40" to every SET 0
    try:
        eng.connect()
        assert wait_until(lambda: ADDR1 in radio.links)
        link = radio.links[ADDR1]
        assert wait_until(lambda: link.b0())
        for _ in range(12):
            eng.set_levels(0, 1.0, 1.0)
            frame = beat(eng, link, clock)
            assert intensities(frame) == ([0] * 4, [0] * 4)
        assert channel(eng)["zeroing"] is True and channel(eng)["strength"] == 40
    finally:
        eng.stop()


def test_a_limit_that_cannot_be_written_drops_the_connection():
    eng, radio, _clock = make()
    radio.fail_bf = True
    try:
        eng.connect()
        assert wait_until(lambda: ADDR1 in radio.links and radio.links[ADDR1].closed)
        assert not eng.is_connected
        assert "limit" in eng.status_snapshot()["error"]
    finally:
        eng.stop()


def test_let_go_while_connecting_writes_nothing_to_the_device():
    eng, radio, _clock = make()
    radio.open_delay = 0.3
    try:
        eng.connect()
        assert wait_until(lambda: radio.scans >= 1)
        time.sleep(0.05)                          # the connect is under way
        eng.release()
        assert wait_until(lambda: ADDR1 in radio.links and radio.links[ADDR1].closed)
        time.sleep(0.1)
        assert radio.links[ADDR1].writes == []    # not even its limit
        assert not eng.is_connected
    finally:
        eng.stop()


def test_a_slot_emptied_while_connecting_writes_nothing_to_the_device():
    eng, radio, _clock = make()
    radio.open_delay = 0.3
    try:
        eng.connect()
        assert wait_until(lambda: radio.scans >= 1)
        time.sleep(0.05)
        eng.configure([{}, {}])                   # forgotten meanwhile
        assert wait_until(lambda: ADDR1 in radio.links and radio.links[ADDR1].closed)
        time.sleep(0.1)
        assert radio.links[ADDR1].writes == []    # the limit it would keep: not written
        assert not eng.is_connected
    finally:
        eng.stop()


def test_let_go_while_the_limit_is_being_written_installs_nothing():
    eng, radio, _clock = make()
    radio.write_delay = 0.3
    try:
        eng.connect()
        assert wait_until(lambda: ADDR1 in radio.links)
        eng.release()
        link = radio.links[ADDR1]
        assert wait_until(lambda: link.closed)
        time.sleep(0.1)
        assert not eng.is_connected and link.b0() == []
        assert eng.status_snapshot()["wanted"] is False
    finally:
        eng.stop()


def test_a_slot_emptied_while_the_limit_is_being_written_installs_nothing():
    eng, radio, _clock = make()
    radio.write_delay = 0.3
    try:
        eng.connect()
        assert wait_until(lambda: ADDR1 in radio.links)
        eng.configure([{}, {}])                   # forgotten meanwhile
        link = radio.links[ADDR1]
        assert wait_until(lambda: link.closed)
        time.sleep(0.1)
        assert not eng.is_connected and link.b0() == []
    finally:
        eng.stop()


def test_a_limit_lowered_while_connecting_still_reaches_the_device():
    eng, radio, clock = make()
    radio.write_delay = 0.3
    try:
        eng.connect()
        assert wait_until(lambda: ADDR1 in radio.links)
        eng.configure([{"address": ADDR1, "channels": {"A": {"limit": 10}}}, {}])
        link = radio.links[ADDR1]
        assert wait_until(lambda: len(link.b0()) >= 1, timeout=3.0)
        assert link.bf()[-1] == proto.encode_bf(10, 200, 160, 160, 0, 0)
        # ...and before the first output frame
        assert link.writes.index(link.bf()[-1]) < link.writes.index(link.b0()[0])
    finally:
        eng.stop()


def test_stop_while_connecting_closes_the_link():
    eng, radio, _clock = make()
    radio.write_delay = 0.5
    eng.connect()
    assert wait_until(lambda: ADDR1 in radio.links)
    eng.stop()
    assert radio.links[ADDR1].closed
    assert not eng.is_connected


def test_windows_giving_up_on_a_connect_does_not_end_the_engine():
    eng, radio, _clock = make()
    radio.cancel_opens = 1                        # the first connect: cancelled by Windows
    try:
        eng.connect()
        assert wait_until(lambda: radio.scans >= 1 and radio.cancel_opens == 0)
        assert wait_until(lambda: eng.status_snapshot()["error"] != "")
        assert not eng.is_connected
        eng.connect()                             # pressed again: it still works
        assert wait_until(lambda: eng.is_connected)
    finally:
        eng.stop()


def test_windows_giving_up_on_a_write_drops_the_device_not_the_engine(rig):
    eng, radio, link, clock = rig
    link.cancel_writes = True
    clock.t += 0.1
    eng.tick()
    assert wait_until(lambda: radio.links[ADDR1] is not link and eng.is_connected, timeout=6.0)


def test_battery_and_name(rig):
    eng, *_ = rig
    assert wait_until(lambda: eng.status_snapshot()["slots"][0]["battery"] == 77)
    assert eng.status_snapshot()["slots"][0]["name"] == proto.DEVICE_NAME


# ---- levels ------------------------------------------------------------

def test_a_contact_moves_the_intensity_never_the_strength(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    for _ in range(12):                           # 1.2 s: past the rise time
        eng.set_levels(0, 1.0, 0.5)
        frame = beat(eng, link, clock)
    assert intensities(frame) == ([100] * 4, [50] * 4)
    assert modes(frame) == (proto.MODE_KEEP, proto.MODE_KEEP)
    assert frame[1] >> 4 == 0
    assert link.strength == [0, 0]               # still the device's own


def test_rising_is_slow_and_falling_is_at_once(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    eng.set_levels(0, 1.0, 0.0)
    a, _b = intensities(beat(eng, link, clock))
    # default rise 1 s: 2.5 % per 25 ms
    assert a in ([2, 5, 8, 10], [3, 5, 8, 10])
    eng.set_levels(0, 1.0, 0.0)
    a2, _b = intensities(beat(eng, link, clock))
    assert a2[0] > a[-1] and a2[-1] == 20
    eng.set_levels(0, 0.0, 0.0)
    a3, _b = intensities(beat(eng, link, clock))
    assert a3 == [0] * 4


def test_a_level_nobody_sends_again_plays_nothing(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    for _ in range(12):
        eng.set_levels(0, 1.0, 1.0)
        beat(eng, link, clock)
    eng.set_levels(0, 1.0, 1.0)
    sent_at = clock.t
    # the router stalls: frames keep going out, the level isn't refreshed
    frame = beat(eng, link, clock, 3)
    assert clock.t - sent_at <= limits.LEVEL_TTL_S
    assert intensities(frame) == ([100] * 4, [100] * 4)       # still inside the TTL
    frame = beat(eng, link, clock)
    assert clock.t - sent_at > limits.LEVEL_TTL_S
    assert intensities(frame) == ([0] * 4, [0] * 4)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf"), "x", None])
def test_garbage_levels_are_zero(rig, bad):
    eng, _radio, link, clock = rig
    assert settled(eng)
    for _ in range(12):
        eng.set_levels(0, bad, bad)
        frame = beat(eng, link, clock)
    assert intensities(frame) == ([0] * 4, [0] * 4)


def test_levels_are_clamped_and_a_slot_that_does_not_exist_is_ignored(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    eng.set_levels(7, 1.0, 1.0)
    eng.set_levels(-1, 1.0, 1.0)
    for _ in range(12):
        eng.set_levels(0, 5.0, -3.0)
        frame = beat(eng, link, clock)
    assert intensities(frame) == ([100] * 4, [0] * 4)


def test_the_period_follows_the_setting(rig):
    eng, _radio, link, clock = rig
    eng.configure([{"address": ADDR1, "channels": {"A": {"hz": 10}, "B": {"hz": 2}}}, {}])
    frame = beat(eng, link, clock)
    assert list(frame[4:8]) == [100] * 4          # 10 a second: a 100 ms period
    assert list(frame[12:16]) == [proto.period_byte(500)] * 4


# ---- the strength ------------------------------------------------------

def test_the_pages_strength_climbs_in_steps_waiting_for_each_answer(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    assert eng.set_strength(0, "A", 12) is True
    seen = []
    for _ in range(6):
        frame = beat(eng, link, clock)
        if modes(frame)[0] == proto.MODE_SET:
            seen.append(frame[2])
            assert frame[1] >> 4 != 0
            assert modes(frame)[1] == proto.MODE_KEEP      # B is left alone
    assert seen == [5, 10, 12]
    assert wait_until(lambda: channel(eng)["strength"] == 12)
    assert channel(eng)["want"] is None
    assert channel(eng, name="B")["strength"] == 0


def test_an_unanswered_change_is_asked_again_never_assumed(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    link.answer = False
    eng.set_strength(0, "A", 50)
    first = beat(eng, link, clock)
    assert modes(first)[0] == proto.MODE_SET and first[2] == 5
    for _ in range(3):                            # 0.3 s: still waiting
        frame = beat(eng, link, clock)
        assert modes(frame) == (proto.MODE_KEEP, proto.MODE_KEEP)
        assert frame[1] >> 4 == 0
    clock.t += limits.ACK_WAIT_S                  # no answer
    frame = beat(eng, link, clock)
    # asked again, the same step: what the device last said (0) still stands
    assert modes(frame)[0] == proto.MODE_SET and frame[2] == 5
    assert channel(eng)["strength"] == 0
    assert eng.status_snapshot()["slots"][0]["unanswered"] >= 1


def test_a_silent_device_is_published_once_not_twice_a_second(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    calls = []
    eng.set_state_callback(lambda: calls.append(1))
    link.answer = False
    eng.set_strength(0, "A", 50)
    for _ in range(10):                           # ten unanswered tries
        clock.t += limits.ACK_WAIT_S
        beat(eng, link, clock)
    asks = [f for f in link.b0() if modes(f)[0] == proto.MODE_SET and f[2] == 5]
    assert len(asks) >= 5                         # it kept asking...
    assert eng.status_snapshot()["slots"][0]["unanswered"] >= 1
    assert len(calls) <= 2                        # ...and told the UI once


def test_going_down_is_one_step(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    eng.set_strength(0, "A", 30)
    beat(eng, link, clock, 8)
    assert wait_until(lambda: channel(eng)["strength"] == 30)
    eng.set_strength(0, "A", 3)
    frame = beat(eng, link, clock)
    assert modes(frame)[0] == proto.MODE_SET and frame[2] == 3


def test_the_strength_never_passes_the_soft_limit(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    eng.configure([{"address": ADDR1, "channels": {"A": {"limit": 8}, "B": {}}}, {}])
    eng.set_strength(0, "A", 150)
    beat(eng, link, clock, 6)
    assert link.strength[0] == 8
    assert max(w[2] for w in link.b0()) == 8
    # ...and the new limit went to the device before the next frame
    assert proto.encode_bf(8, 200, 160, 160, 0, 0) in link.writes


def test_a_limit_lowered_under_the_strength_brings_it_down(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    eng.set_strength(0, "A", 50)
    beat(eng, link, clock, 14)
    assert wait_until(lambda: channel(eng)["strength"] == 50)
    eng.configure([{"address": ADDR1, "channels": {"A": {"limit": 8}, "B": {}}}, {}])
    frame = beat(eng, link, clock)
    assert modes(frame)[0] == proto.MODE_SET and frame[2] == 8
    assert wait_until(lambda: channel(eng)["strength"] == 8)
    assert link.strength[0] == 8


def test_no_setting_can_widen_the_limit_past_the_device(rig):
    eng, _radio, link, clock = rig
    eng.configure([{"address": ADDR1,
                    "channels": {"A": {"limit": 5000, "rise_s": 0, "hz": 9999},
                                 "B": {"limit": "x"}}}, {}])
    beat(eng, link, clock)
    assert link.bf()[-1][1] == 200 and link.bf()[-1][2] == 200   # "x": the default
    assert channel(eng)["limit"] == 200


def test_the_wheel_wins(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    link.answer = False
    eng.set_strength(0, "A", 60)
    beat(eng, link, clock)                        # asks for 5, no answer yet
    link.answer = True
    link.wheel(0, 20)                             # turned by hand meanwhile
    assert wait_until(lambda: channel(eng)["strength"] == 20)
    assert channel(eng)["want"] is None
    clock.t += limits.ACK_WAIT_S                  # the lost answer times out
    for _ in range(3):
        frame = beat(eng, link, clock)
        assert modes(frame) == (proto.MODE_KEEP, proto.MODE_KEEP)
    assert link.strength[0] == 20
    assert channel(eng)["strength"] == 20         # ...and the engine still knows it


def test_a_change_the_device_refuses_is_not_asked_again(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    link.obey = False                             # its own limit: it stays at 0
    eng.set_strength(0, "A", 40)
    beat(eng, link, clock)
    assert wait_until(lambda: channel(eng)["want"] is None)
    asks = len([f for f in link.b0() if modes(f)[0] == proto.MODE_SET and f[2] == 5])
    beat(eng, link, clock, 3)
    assert len([f for f in link.b0() if modes(f)[0] == proto.MODE_SET and f[2] == 5]) == asks


def test_set_strength_needs_a_connection_and_a_number(rig):
    eng, *_ = rig
    assert eng.set_strength(1, "A", 10) is False          # nothing in slot 2
    assert eng.set_strength(0, "C", 10) is False
    assert eng.set_strength(5, "A", 10) is False
    for bad in (float("nan"), float("inf"), "x", None):
        assert eng.set_strength(0, "A", bad) is False


# ---- Feel it -----------------------------------------------------------

def test_feel_it_plays_full_intensity_and_ends_by_itself(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    assert eng.test(0, "B", True) is True
    frame = beat(eng, link, clock, 12)
    assert intensities(frame) == ([0] * 4, [100] * 4)
    assert eng.live()[0]["B"]["testing"] is True
    clock.t += limits.TEST_MAX_S
    frame = beat(eng, link, clock)
    assert intensities(frame) == ([0] * 4, [0] * 4)
    assert eng.live()[0]["B"]["testing"] is False


def test_feel_it_switches_off(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    eng.test(0, "A", True)
    beat(eng, link, clock, 4)
    eng.test(0, "A", False)
    assert intensities(beat(eng, link, clock)) == ([0] * 4, [0] * 4)


def test_end_all_ends_feel_it_too(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    eng.test(0, "A", True)
    beat(eng, link, clock, 12)
    count = len(link.b0())
    eng.end_all()
    assert wait_until(lambda: len(link.b0()) > count)     # sent now, not on the beat
    assert intensities(link.b0()[-1]) == ([0] * 4, [0] * 4)
    assert intensities(beat(eng, link, clock)) == ([0] * 4, [0] * 4)
    assert eng.live()[0]["A"]["testing"] is False


# ---- Stop --------------------------------------------------------------

def playing(eng, link, clock, strength=10):
    assert settled(eng)
    eng.set_strength(0, "A", strength)
    for _ in range(14):
        eng.set_levels(0, 1.0, 1.0)
        beat(eng, link, clock)
    assert link.strength[0] == strength


def test_stop_silences_zeroes_and_refuses(rig):
    eng, _radio, link, clock = rig
    playing(eng, link, clock)
    count = len(link.b0())
    eng.set_paused(True)
    assert wait_until(lambda: len(link.b0()) > count)     # sent now, not on the beat
    frame = link.b0()[-1]
    assert intensities(frame) == ([0] * 4, [0] * 4)
    assert is_zeroing(frame)
    assert wait_until(lambda: link.strength == [0, 0])
    # nothing new until it is switched on
    eng.set_levels(0, 1.0, 1.0)
    assert eng.set_strength(0, "A", 10) is False
    assert eng.test(0, "A", True) is False
    frame = beat(eng, link, clock, 3)
    assert intensities(frame) == ([0] * 4, [0] * 4)
    assert link.strength == [0, 0]
    eng.set_paused(False)
    for _ in range(12):
        eng.set_levels(0, 1.0, 0.0)
        frame = beat(eng, link, clock)
    assert intensities(frame)[0] == [100] * 4
    assert link.strength == [0, 0]               # the strength stays down


def test_stop_zeroes_whatever_the_engine_believed(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    link.strength = [30, 0]                       # a wheel turn the engine never heard of
    assert channel(eng)["strength"] == 0
    first = len(link.b0())
    eng.set_paused(True)
    assert wait_until(lambda: link.strength == [0, 0])
    assert any(is_zeroing(f) for f in link.b0()[first:])


def test_stop_wins_over_a_climb_in_flight_and_a_wheel_report(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    eng.set_strength(0, "A", 60)
    beat(eng, link, clock, 4)                     # climbing: 5, 10, 15, 20
    link.answer = False
    beat(eng, link, clock)                        # a step in flight, unanswered
    link.answer = True
    eng.set_paused(True)
    link.wheel(0, 24)                             # ...and the wheel moves too
    clock.t += limits.ACK_WAIT_S
    beat(eng, link, clock, 3)
    assert wait_until(lambda: link.strength == [0, 0])
    assert wait_until(lambda: channel(eng)["strength"] == 0)


def test_while_stopped_the_wheel_is_brought_back_to_zero(rig):
    eng, _radio, link, clock = rig
    assert settled(eng)
    eng.set_paused(True)
    beat(eng, link, clock, 2)
    link.wheel(1, 15)
    beat(eng, link, clock, 2)
    assert wait_until(lambda: link.strength == [0, 0])


def test_end_all_silences_and_keeps_the_strength(rig):
    eng, _radio, link, clock = rig
    playing(eng, link, clock, 5)
    count = len(link.b0())
    eng.end_all()
    assert wait_until(lambda: len(link.b0()) > count)
    assert intensities(link.b0()[-1]) == ([0] * 4, [0] * 4)
    assert link.strength[0] == 5


# ---- letting go --------------------------------------------------------

def test_release_zeroes_twice_and_stops_reconnecting(rig):
    eng, radio, link, _clock = rig
    eng.release()
    assert wait_until(lambda: link.closed)
    for frame in link.b0()[-2:]:
        assert is_zeroing(frame)
        assert intensities(frame) == ([0] * 4, [0] * 4)
    assert not eng.is_connected
    scans = radio.scans
    time.sleep(0.1)
    assert radio.scans == scans


def test_stop_zeroes_before_closing():
    eng, radio, _clock = make()
    eng.connect()
    assert wait_until(lambda: eng.is_connected)
    link = radio.links[ADDR1]
    eng.stop()
    assert link.closed
    assert is_zeroing(link.b0()[-1])
    assert not eng.is_connected


def test_a_failed_write_drops_the_device(rig):
    eng, radio, link, clock = rig
    radio.found = []                              # ...and it is gone from the air
    link.fail = True
    clock.t += 0.1
    eng.tick()
    assert wait_until(lambda: not eng.is_connected)
    assert wait_until(lambda: link.closed)
    assert any("write failed" in line for line in radio.logs)


def test_a_write_that_hangs_drops_the_device(rig):
    eng, radio, link, clock = rig
    radio.found = []
    link.hang = True
    clock.t += 0.1
    eng.tick()
    assert wait_until(lambda: not eng.is_connected, timeout=3.0)
    assert wait_until(lambda: link.closed, timeout=3.0)


def test_a_lost_link_is_still_told_to_go_to_zero(rig):
    eng, radio, link, clock = rig
    playing(eng, link, clock)
    radio.found = []
    link.on_lost()                                # the callback, the radio still up
    assert wait_until(lambda: link.closed)
    assert is_zeroing(link.b0()[-1])
    assert link.strength == [0, 0]


def test_a_dropped_link_is_found_again_and_starts_from_zero(rig):
    eng, radio, link, clock = rig
    assert settled(eng)
    eng.set_strength(0, "A", 5)
    beat(eng, link, clock, 4)
    link.on_lost()
    assert wait_until(lambda: radio.links[ADDR1] is not link and eng.is_connected)
    again = radio.links[ADDR1]
    assert wait_until(lambda: again.b0())
    assert is_zeroing(again.b0()[0])
    assert channel(eng)["want"] is None


def test_a_late_callback_of_an_old_link_touches_nothing(rig):
    eng, radio, link, clock = rig
    link.on_lost()
    assert wait_until(lambda: radio.links[ADDR1] is not link and eng.is_connected)
    again = radio.links[ADDR1]
    assert settled(eng)
    link.on_lost()                                # the old link's, seconds late
    link.on_notify(bytes([0xB1, 0, 99, 99]))
    time.sleep(0.05)
    assert eng.is_connected and not again.closed
    assert channel(eng)["strength"] == 0


# ---- two slots ---------------------------------------------------------

def two():
    eng, radio, clock = make((ADDR1, ADDR2))
    eng.connect()
    assert wait_until(lambda: eng.connected_slots() == {0, 1})
    return eng, radio, clock, radio.links[ADDR1], radio.links[ADDR2]


def test_each_slot_plays_its_own_levels():
    eng, radio, clock, one, two_ = two()
    try:
        assert settled(eng, 0) and settled(eng, 1)
        for _ in range(12):
            eng.set_levels(0, 1.0, 0.0)
            eng.set_levels(1, 0.0, 0.3)
            beat(eng, one, clock)
            assert wait_until(lambda: len(two_.b0()) >= len(one.b0()) - 1)
        assert intensities(one.b0()[-1]) == ([100] * 4, [0] * 4)
        assert intensities(two_.b0()[-1]) == ([0] * 4, [30] * 4)
        eng.set_strength(1, "B", 4)
        beat(eng, two_, clock, 3)
        assert two_.strength == [0, 4] and one.strength == [0, 0]
    finally:
        eng.stop()


def test_a_slot_keeps_its_device_by_address():
    eng, radio, clock = make((ADDR1, ADDR2), bind=False)
    try:
        eng.configure([{"address": ADDR2}, {"address": ADDR1}])
        eng.start(True)                           # no Connect: the slots' own
        assert wait_until(lambda: eng.connected_slots() == {0, 1})
        assert [s["address"] for s in eng.status_snapshot()["slots"]] == [ADDR2, ADDR1]
    finally:
        eng.stop()


def test_both_are_zeroed_before_either_is_disconnected():
    eng, radio, clock, one, two_ = two()
    order = []
    for name, link in (("one", one), ("two", two_)):
        real_write, real_close = link.write, link.close

        async def write(data, name=name, real=real_write):
            if data[0] == 0xB0 and is_zeroing(data):
                order.append(("zero", name))
            await real(data)

        async def close(name=name, real=real_close):
            order.append(("close", name))
            await real()
        link.write, link.close = write, close
    eng.stop()
    closes = [i for i, (what, _n) in enumerate(order) if what == "close"]
    zeros = [i for i, (what, _n) in enumerate(order) if what == "zero"]
    assert len(closes) == 2 and {n for w, n in order if w == "zero"} == {"one", "two"}
    assert max(zeros) < min(closes)


def test_one_coyote_that_hangs_does_not_keep_the_other_from_zero():
    eng, radio, clock, one, two_ = two()
    assert settled(eng, 1)
    eng.set_strength(1, "A", 10)
    beat(eng, two_, clock, 4)
    assert two_.strength[0] == 10
    one.hang = True                               # its radio stops answering
    started = time.monotonic()
    eng.stop()
    assert time.monotonic() - started < 4.0
    assert two_.strength == [0, 0] and two_.closed
    assert is_zeroing(two_.b0()[-1])


def test_a_slow_disconnect_does_not_keep_the_other_open():
    eng, radio, clock, one, two_ = two()
    one.close_delay = 5.0
    started = time.monotonic()
    eng.stop()
    assert time.monotonic() - started < 4.0
    assert two_.closed and two_.strength == [0, 0]
    assert one.strength == [0, 0]                 # zeroed all the same


def test_one_goodbye_windows_gives_up_on_takes_nothing_from_the_other():
    eng, radio, clock, one, two_ = two()
    assert settled(eng, 1)
    eng.set_strength(1, "A", 10)
    beat(eng, two_, clock, 4)
    assert two_.strength[0] == 10
    one.cancel_writes = True
    eng.stop()
    assert two_.strength == [0, 0] and two_.closed
    assert one.closed


def test_let_go_with_a_goodbye_windows_gives_up_on_still_closes_both():
    eng, radio, clock, one, two_ = two()
    try:
        one.cancel_writes = True
        eng.release()
        assert wait_until(lambda: one.closed and two_.closed)
        assert two_.strength == [0, 0]
    finally:
        eng.stop()


def test_quitting_right_after_forget_still_zeroes_that_coyote():
    eng, radio, clock = make()
    eng.connect()
    assert wait_until(lambda: eng.is_connected)
    link = radio.links[ADDR1]
    assert settled(eng)
    eng.set_strength(0, "A", 10)
    beat(eng, link, clock, 4)
    assert link.strength[0] == 10
    eng.configure([{}, {}])                       # Forget...
    eng.stop()                                    # ...and quit, at once
    assert link.strength == [0, 0] and link.closed
    assert is_zeroing(link.b0()[-1])


def test_let_go_shows_both_gone_at_once_even_if_one_hangs():
    eng, radio, clock, one, two_ = two()
    try:
        one.hang = True
        eng.release()
        assert wait_until(lambda: not eng.is_connected, timeout=1.0)
        assert wait_until(lambda: two_.closed and two_.strength == [0, 0])
    finally:
        eng.stop()


def test_a_slot_given_another_device_lets_go_of_the_old_one():
    eng, radio, clock = make((ADDR1,))
    try:
        eng.connect()
        assert wait_until(lambda: eng.is_connected)
        link = radio.links[ADDR1]
        eng.configure([{"address": ""}, {}])      # forgotten
        assert wait_until(lambda: link.closed)
        assert is_zeroing(link.b0()[-1])
        assert not eng.is_connected
        scans = radio.scans
        time.sleep(0.1)
        assert radio.scans == scans              # not taken again by itself
    finally:
        eng.stop()


def test_swapping_slots_moves_each_device():
    eng, radio, clock, one, two_ = two()
    try:
        eng.configure([{"address": ADDR2}, {"address": ADDR1}])
        assert wait_until(lambda: one.closed and two_.closed)
        eng.connect()
        assert wait_until(lambda: eng.connected_slots() == {0, 1})
        assert [s["address"] for s in eng.status_snapshot()["slots"]] == [ADDR2, ADDR1]
        again = radio.all_links[2:]
        assert len(again) == 2 and wait_until(lambda: all(link.b0() for link in again))
        assert all(is_zeroing(link.b0()[0]) for link in again)
    finally:
        eng.stop()


# ---- lifecycle ---------------------------------------------------------

def test_nothing_starts_without_auto_connect():
    eng, radio, _clock = make()
    try:
        eng.start(False)
        time.sleep(0.1)
        assert radio.scans == 0 and not eng.is_connected
    finally:
        eng.stop()


def test_the_feature_switched_off_and_on_again():
    eng, radio, _clock = make()
    eng.start(True)
    assert wait_until(lambda: eng.is_connected)
    eng.stop()
    assert not eng.is_connected
    eng.start(True)
    try:
        assert wait_until(lambda: eng.is_connected)
        assert wait_until(lambda: radio.links[ADDR1].b0())
        assert is_zeroing(radio.links[ADDR1].b0()[0])
    finally:
        eng.stop()


def test_the_state_callback_hears_a_connection():
    eng, radio, _clock = make()
    calls = []
    eng.set_state_callback(lambda: calls.append(eng.is_connected))
    try:
        eng.connect()
        assert wait_until(lambda: True in calls)
    finally:
        eng.stop()
    assert calls[-1] is False


def test_unavailable_radio_says_why():
    class NoRadio:
        available = False
        unavailable_reason = "bleak is not installed"

    eng = CoyoteEngine(radio_factory=NoRadio, beat=False)
    snap = eng.status_snapshot()
    assert snap["available"] is False and "bleak" in snap["error"]
    assert len(snap["slots"]) == limits.SLOTS
