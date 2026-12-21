"""tools/coyote_probe.py against a fake Coyote: the bench tool is run on a
body, so its own rules are pinned -- a pulse never plays without a typed
yes, nor before the device has said 0 and then exactly the strength asked
for; no strength past its ceiling, in any frame; it stops when the device
reports more; every strength it raised is set back to 0, an error or
Ctrl+C before the deliberate link cut included; and it only says "set to 0"
when the writes went out."""

import asyncio
import importlib.util
import sys
from pathlib import Path

import pytest

import coyote_protocol as proto

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def probe():
    pytest.importorskip("bleak")
    path = REPO / "tools" / "coyote_probe.py"
    spec = importlib.util.spec_from_file_location("coyote_probe", path)
    mod = importlib.util.module_from_spec(spec)
    old_path = list(sys.path)
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = old_path
    return mod


class FakeClient:
    """Answers a B0 that carries a sequence number, like the device."""

    def __init__(self, strength=(0, 0)):
        self.writes = []
        self.notify = None
        self.strength = list(strength)
        self.limit = [200, 200]
        self.answer = True
        self.obey = True
        self.fail_after = None          # raise on the n-th write from now
        self.wheel_after = None         # (n-th B0 from now, channel, value)
        self.disconnected = False
        self.address = "AA:01"

    async def connect(self):
        return True

    async def disconnect(self):
        if not self.disconnected:               # the first cut is the one that counts
            self.disconnected_after = len(self.writes)
        self.disconnected = True

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.disconnect()

    async def start_notify(self, _uuid, callback):
        self.notify = callback

    async def read_gatt_char(self, _uuid):
        return bytearray([64])

    async def write_gatt_char(self, _uuid, data, response=False):
        if self.fail_after is not None:
            self.fail_after -= 1
            if self.fail_after < 0:
                raise OSError("radio gone")
        data = bytes(data)
        self.writes.append(data)
        if data[0] == 0xBF:
            self.limit = [data[1], data[2]]
            return
        seq = data[1] >> 4
        for i, shift in ((0, 2), (1, 0)):
            if self.obey and (data[1] >> shift) & 3 == proto.MODE_SET:
                self.strength[i] = min(data[2 + i], self.limit[i])
        if seq and self.answer and self.notify is not None:
            self.notify(None, bytearray([0xB1, seq, *self.strength]))
        if self.wheel_after is not None:
            n, channel, value = self.wheel_after
            if n <= 0:
                self.wheel_after = None
                self.strength[channel] = value
                self.notify(None, bytearray([0xB1, 0, *self.strength]))
            else:
                self.wheel_after = (n - 1, channel, value)

    def b0(self):
        return [w for w in self.writes if w[0] == 0xB0]

    def played(self):
        return [f for f in self.b0() if any(f[8:12]) or any(f[16:20])]


def zeroing(frame):
    return frame[0] == 0xB0 and frame[1] & 0x0F == 0x0F and frame[2] == frame[3] == 0


@pytest.fixture
def fast(probe, monkeypatch):
    """No waiting: the beat is the real tool's business, not these tests'."""
    async def at_once(_deadline):
        await asyncio.sleep(0)
    monkeypatch.setattr(probe, "precise_sleep_until", at_once)
    monkeypatch.setattr(probe, "ANSWER_WAIT_S", 0.05)
    real_sleep = asyncio.sleep

    async def short(seconds, *a, **k):
        await real_sleep(0)
    monkeypatch.setattr(probe.asyncio, "sleep", short)


def typed(monkeypatch, *answers):
    it = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _q="": next(it, ""))


def run(coro):
    return asyncio.run(coro)


async def session(probe, client):
    s = probe.Session(client, {})
    await s.start()
    return s


def test_its_own_ceiling(probe):
    assert probe.MAX_STRENGTH <= 30
    assert probe.MAX_SECONDS <= 10


@pytest.mark.parametrize("command", ["pulse", "deadman", "drop", "bench"])
def test_no_flag_skips_the_question(probe, command):
    with pytest.raises(SystemExit):
        probe.main([command, "--yes"])


def test_deadman_is_skipped_without_a_typed_yes(probe, fast, monkeypatch):
    client = FakeClient()
    typed(monkeypatch, "")

    async def go():
        s = await session(probe, client)
        await probe.do_deadman(s, "A", 5, 100)
        return s
    s = run(go())
    assert client.writes == [] and s.report["deadman"] == {"skipped": True}


def test_a_pulse_is_skipped_without_a_typed_yes(probe, fast, monkeypatch):
    client = FakeClient()
    for answer in ("y", "", "YES please", "no"):
        typed(monkeypatch, answer)

        async def go():
            s = await session(probe, client)
            await probe.do_pulse(s, "A", 5, 0.2, 100)
            return s
        s = run(go())
        assert client.writes == []
        assert s.report["pulse"] == {"skipped": True}


def test_a_pulse_confirms_zero_then_the_strength_plays_and_goes_back(probe, fast, monkeypatch):
    client = FakeClient(strength=(12, 9))          # left up by an earlier session
    typed(monkeypatch, "yes", "a tingle")

    async def go():
        s = await session(probe, client)
        await probe.do_pulse(s, "B", 5, 0.2, 50)
        return s
    s = run(go())
    frames = client.b0()
    assert zeroing(frames[0])                      # zero first
    first_played = frames.index(client.played()[0])
    raised = [f for f in frames[:first_played] if f[3] == 5]
    assert raised                                  # then the strength, before any output
    assert max(f[2] for f in frames) == 0          # channel A never raised
    assert not any(any(f[8:12]) for f in frames)   # ...nor played
    assert list(client.played()[0][12:16]) == [proto.period_byte(20)] * 4     # 50 a second
    assert client.strength == [0, 0]
    assert s.report["pulse"]["felt"] == "a tingle"
    assert s.report["pulse"]["back_to_zero"] == [0, 0]


def test_no_answer_to_zero_and_nothing_plays(probe, fast, monkeypatch):
    client = FakeClient(strength=(80, 0))
    client.answer = False
    typed(monkeypatch, "yes")

    async def go():
        s = await session(probe, client)
        await probe.do_pulse(s, "A", 5, 0.2, 100)
        return s
    s = run(go())
    assert client.played() == []
    assert "didn't confirm" in s.report["pulse"]["aborted"]


def test_a_device_that_does_not_take_the_strength_gets_no_pulse(probe, fast, monkeypatch):
    client = FakeClient(strength=(80, 0))          # stuck at 80, answers "80"
    client.obey = False
    typed(monkeypatch, "yes")

    async def go():
        s = await session(probe, client)
        await probe.do_pulse(s, "A", 5, 0.2, 100)
        return s
    s = run(go())
    assert client.played() == []
    assert "aborted" in s.report["pulse"]


def test_it_stops_when_the_wheel_goes_past_the_ceiling(probe, fast, monkeypatch):
    client = FakeClient()
    typed(monkeypatch, "yes")

    async def go():
        s = await session(probe, client)
        client.wheel_after = (5, 0, 90)            # mid-pulse: someone turns it up
        await probe.do_pulse(s, "A", 5, 5.0, 100)
        return s                                   # no end() here: the abort zeroes itself
    s = run(go())
    assert "90" in s.report["pulse"]["aborted"]
    assert len(client.played()) < 10               # nowhere near 5 s of frames
    assert all(zeroing(f) for f in client.b0()[-2:])
    assert client.strength == [0, 0]


def test_an_unconfirmed_strength_is_zeroed_at_once_not_at_the_next_prompt(
        probe, fast, monkeypatch):
    client = FakeClient(strength=(60, 0))
    typed(monkeypatch, "yes")

    async def go():
        s = await session(probe, client)
        real = client.write_gatt_char

        async def refuses_first_zero(uuid, data, response=False):
            client.obey = len(client.writes) >= 1      # ignores the first frame only
            await real(uuid, data, response)
        client.write_gatt_char = refuses_first_zero
        await probe.do_deadman(s, "A", 5, 100)
        return s
    s = run(go())
    assert "aborted" in s.report["deadman"] and client.played() == []
    assert client.strength == [0, 0]               # not left at 60 while a prompt waits


def test_a_ctrl_c_pressed_at_a_prompt_does_not_skip_the_zero(probe, fast, capsys):
    client = FakeClient(strength=(20, 0))

    async def go():
        s = await session(probe, client)
        asyncio.current_task().cancel()            # delivered at the next await
        await probe.end(s)
    run(go())
    assert client.strength == [0, 0]
    assert all(zeroing(f) for f in client.b0()[-2:])
    assert "both strengths set to 0" in capsys.readouterr().out


def test_no_strength_past_the_ceiling_in_any_frame(probe, fast, monkeypatch):
    client = FakeClient()
    typed(monkeypatch, "yes", "", "yes", "")

    async def go():
        s = await session(probe, client)
        await probe.do_pulse(s, "A", 180, 0.2, 100)
        await probe.do_limit(s, 29, 29, 160, 0)
        await s.frame(1, proto.MODE_SET, proto.MODE_SET, 200, 150)    # whatever is asked
    run(go())
    assert max(max(f[2], f[3]) for f in client.b0()) == probe.MAX_STRENGTH


def test_zero_sets_both_to_zero_twice_and_says_whether_it_went(probe, fast, capsys):
    client = FakeClient(strength=(9, 9))

    async def go():
        s = await session(probe, client)
        return await s.zero()
    assert run(go()) is True
    assert len(client.b0()) == 2 and all(zeroing(f) for f in client.b0())
    assert client.strength == [0, 0]

    dead = FakeClient(strength=(9, 9))
    dead.fail_after = 0

    async def gone():
        s = await session(probe, dead)
        ok = await s.zero()
        await probe.end(s)
        return ok
    assert run(gone()) is False
    out = capsys.readouterr().out
    assert "COULD NOT SET" in out and "both strengths set to 0" not in out


def test_limit_writes_what_was_asked_and_checks_it_holds(probe, fast):
    client = FakeClient()

    async def go():
        s = await session(probe, client)
        await probe.do_limit(s, 20, 15, 160, 0)
        return s
    s = run(go())
    assert client.writes[0] == proto.encode_bf(20, 15, 160, 160, 0, 0)
    assert s.report["limit"]["held"] is True
    assert s.report["limit"]["asked"] == 30 <= probe.MAX_STRENGTH
    assert client.strength == [0, 0]               # set back afterwards


def test_a_limit_that_does_not_hold_is_said_and_stays_under_the_ceiling(probe, fast):
    client = FakeClient()

    async def go():
        s = await session(probe, client)
        real = client.write_gatt_char

        async def no_limit(uuid, data, response=False):
            await real(uuid, data, response)
            client.limit = [200, 200]              # a device that ignores BF
        client.write_gatt_char = no_limit
        await probe.do_limit(s, 20, 20, 160, 0)
        return s
    s = run(go())
    assert s.report["limit"]["held"] is False
    assert max(max(f[2], f[3]) for f in client.b0()) <= probe.MAX_STRENGTH


def test_a_high_limit_is_written_but_not_asked_past(probe, fast):
    client = FakeClient()

    async def go():
        s = await session(probe, client)
        await probe.do_limit(s, 200, 200, 160, 0)
        return s
    s = run(go())
    assert client.writes[0] == proto.encode_bf(200, 200, 160, 160, 0, 0)
    assert "held" not in s.report["limit"]
    assert max((f[2] for f in client.b0()), default=0) == 0


def test_query_changes_nothing(probe, fast):
    client = FakeClient(strength=(7, 3))

    async def go():
        s = await session(probe, client)
        await probe.do_query(s)
        return s
    s = run(go())
    assert s.report["query"] == {"answered": True, "strength": [7, 3]}
    assert client.strength == [7, 3]
    assert all(f[1] & 0x0F == 0 for f in client.b0())  # every mode: keep


def test_listen_sends_only_silent_frames(probe, fast, monkeypatch):
    client = FakeClient()
    ticks = iter(range(0, 1000))
    monkeypatch.setattr(probe.time, "perf_counter", lambda: next(ticks) * 0.02)

    async def go():
        s = await session(probe, client)
        await probe.do_listen(s, 0.2)
    run(go())
    assert client.b0()
    for f in client.b0():
        assert f[1] == 0 and not any(f[8:12]) and not any(f[16:20])


@pytest.mark.parametrize("typed_in, want", [
    (["a"], "a"), (["C"], "c"), ([" b "], "b"),
    (["cut immediately", "a"], "a"),        # 2026-12-16: read as "c" before
    (["yes", "c"], "c"), (["x", "y", "z"], ""), ([""], "")])
def test_an_answer_is_one_letter_on_its_own(probe, monkeypatch, typed_in, want):
    typed(monkeypatch, *typed_in)
    assert probe.choose("Which?") == want


def test_a_drop_answered_in_words_is_not_taken_for_kept_going(probe, fast, monkeypatch, capsys):
    client = FakeClient()
    drop_rig(probe, monkeypatch, client)
    typed(monkeypatch, "yes", "cut imidiately", "a")
    report = {}
    run(probe.drop_test(Dev(), report, "A", 20, 100))
    assert report["drop"]["answer"] == "a"
    assert "IMPORTANT" not in capsys.readouterr().out


# ---- drop: the one command that disconnects without zeroing, on purpose ----

class Dev:
    address = "AA:01"


def drop_rig(probe, monkeypatch, client):
    monkeypatch.setattr(probe, "BleakClient", lambda dev, timeout=15.0: client)

    async def find(address, seconds):
        return Dev(), "47L121000", -50
    monkeypatch.setattr(probe, "find", find)


def test_drop_cuts_the_link_without_zeroing_only_after_a_full_pulse(probe, fast, monkeypatch):
    client = FakeClient()
    drop_rig(probe, monkeypatch, client)
    typed(monkeypatch, "yes", "a")
    report = {}
    run(probe.drop_test(Dev(), report, "A", 5, 100))
    cut = client.disconnected_after
    before_cut = client.writes[:cut]
    assert any(any(f[8:12]) for f in before_cut if f[0] == 0xB0)       # it played
    assert any(before_cut[-1][8:12])               # the last frame before the cut: full
    assert report["drop"]["answer"] == "a" and report["drop"]["reconnected"] is True
    assert client.strength == [0, 0]               # zeroed after the reconnect


def test_drop_zeroes_first_when_anything_goes_wrong_before_the_cut(probe, fast, monkeypatch):
    client = FakeClient()
    drop_rig(probe, monkeypatch, client)
    typed(monkeypatch, "yes")

    class Boom(Exception):
        pass

    real = probe.Session.play

    async def play(self, *a, **k):
        await self.frame(intensity_a=[50] * 4)     # it has started playing...
        raise Boom("write error mid-pulse")
    monkeypatch.setattr(probe.Session, "play", play)
    with pytest.raises(Boom):
        run(probe.drop_test(Dev(), {}, "A", 20, 100))
    monkeypatch.setattr(probe.Session, "play", real)
    assert client.disconnected
    last = client.writes[:client.disconnected_after][-2:]
    assert all(zeroing(f) for f in last)           # zero, twice, before the disconnect
    assert client.strength == [0, 0]


def test_drop_aborts_and_zeroes_when_the_strength_is_not_confirmed(probe, fast, monkeypatch):
    client = FakeClient(strength=(80, 0))
    client.obey = False
    drop_rig(probe, monkeypatch, client)
    typed(monkeypatch, "yes")
    report = {}
    run(probe.drop_test(Dev(), report, "A", 5, 100))
    assert "aborted" in report["drop"] and client.played() == []
    assert all(zeroing(f) for f in client.writes[:client.disconnected_after][-2:])


def test_drop_is_skipped_without_a_typed_yes(probe, fast, monkeypatch):
    client = FakeClient()
    drop_rig(probe, monkeypatch, client)
    typed(monkeypatch, "sure")
    report = {}
    run(probe.drop_test(Dev(), report, "A", 5, 100))
    assert report["drop"] == {"skipped": True} and client.writes == []
