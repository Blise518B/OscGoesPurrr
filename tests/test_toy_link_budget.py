"""What one toy's Bluetooth link can carry (2026-12-07).

A Lovense Gemini ran a minute behind after a long touch: in use, its
link carried ~11 writes/s while OGP asked for ~20 (two motors, a write
each), and Windows queues the rest without a word. So a toy's motors share
a budget of TOY_WRITES_PER_S writes, a one-step wobble waits until it holds,
a level on the step already sent is no write -- and a stop is never held.
While a toy buzzes the background toy scan waits for a pause, since a scan
takes radio time from the same links.
"""
import asyncio
import math
import queue
import random

import pytest

import constants as C
import haptic_engine
from buttplug import OutputType
from send_gate import FeatureSendGate, level_step

GAP = 1000.0 / C.TOY_WRITES_PER_S
HOLD = C.TOY_WOBBLE_HOLD_MS
A, B = ("Gemini", 0), ("Gemini", 1)
S = 20                                      # a Lovense vibe's steps


def _gate():
    return FeatureSendGate(1000.0 / C.HAPTIC_MAX_SEND_HZ, toy_gap_ms=GAP,
                           wobble_hold_ms=HOLD, wobble_band=C.TOY_WOBBLE_BAND)


def lv(step):
    """A level squarely inside `step` of 20."""
    return (step - 0.5) / S


class TestSteps:
    def test_steps_are_the_toy_servers_own(self):
        # buttplug's convert_to_step: ceil, any level above zero is step 1+
        assert level_step(0.0, S) == 0
        assert level_step(0.0001, S) == 1
        assert level_step(0.05, S) == 1
        assert level_step(0.051, S) == 2
        assert level_step(1.0, S) == S

    def test_a_level_on_the_step_already_sent_is_no_write(self):
        g = _gate()
        assert g.try_paced(A, 0.31, S, 0.0)             # step 7
        assert not g.try_paced(A, 0.33, S, 500.0)       # still step 7
        assert not g.is_pending(A, 0.33)                # nothing waits either


class TestWobble:
    def test_a_start_from_rest_goes_at_once(self):
        assert _gate().try_paced(A, lv(1), S, 0.0)

    def test_a_stop_goes_at_once(self):
        g = _gate()
        assert g.try_paced(A, lv(6), S, 0.0)
        assert g.try_paced(A, 0.0, S, 20.0)             # inside budget and hold

    def test_a_one_step_change_waits_until_it_holds(self):
        g = _gate()
        assert g.try_paced(A, lv(6), S, 0.0)
        assert not g.try_paced(A, lv(7), S, 1000.0)
        assert g.is_pending(A, lv(7))                   # the engine keeps passing
        assert not g.try_paced(A, lv(7), S, 1000.0 + HOLD - 1)
        assert g.try_paced(A, lv(7), S, 1000.0 + HOLD)

    def test_a_wobble_that_flips_back_never_goes_out(self):
        g = _gate()
        assert g.try_paced(A, lv(6), S, 0.0)
        t = 1000.0
        for step in [7, 6, 5, 6, 7, 6, 5, 6] * 5:
            assert not g.try_paced(A, lv(step), S, t)
            t += 50.0

    def test_a_jump_goes_at_once(self):
        g = _gate()
        assert g.try_paced(A, lv(6), S, 0.0)
        assert g.try_paced(A, lv(8), S, 1000.0)

    def test_the_band_is_a_share_of_the_range_never_under_a_step(self):
        g = _gate()
        assert g._band(20) == 1
        assert g._band(100) == 5
        assert g._band(10) == 1


class TestToyBudget:
    def test_two_motors_share_the_toys_budget(self):
        g = _gate()
        assert g.try_paced(A, lv(10), S, 0.0)
        assert not g.try_paced(B, lv(10), S, 1.0)       # the link is busy
        assert g.try_paced(B, lv(10), S, GAP)

    def test_one_motor_alone_gets_the_whole_budget(self):
        g = _gate()
        sent, tick = 0, 0
        while tick < 1000:                               # 10 s of 10 ms passes
            step = (4, 10, 16)[tick % 3]                 # keeps jumping
            sent += g.try_paced(A, lv(step), S, tick * 10.0)
            tick += 1
        assert sent == 10 * C.TOY_WRITES_PER_S

    def test_a_stop_is_never_held_by_the_budget(self):
        g = _gate()
        assert g.try_paced(A, lv(10), S, 0.0)
        assert g.try_paced(B, lv(10), S, GAP)
        assert g.try_paced(A, 0.0, S, GAP + 20)         # 20 ms after B's write

    def test_stops_go_first_then_jumps_then_whoever_waited_longest(self):
        g = _gate()
        g.try_paced(A, lv(6), S, 0.0)
        g.try_paced(B, lv(6), S, GAP)
        t = 1000.0
        stop = g.paced_order([(A, lv(15), S), (B, 0.0, S)], t)
        assert [k for k, *_ in stop] == [B, A]
        jump = g.paced_order([(A, lv(7), S), (B, lv(12), S)], t + 1)
        assert [k for k, *_ in jump] == [B, A]

    def test_two_motors_that_keep_changing_take_turns(self):
        g = _gate()
        writes, tick = {A: 0, B: 0}, 0
        while tick < 1000:                               # 10 s of 10 ms passes
            a, b = (4, 10, 16)[tick % 3], (5, 11, 17)[tick % 3]
            for key, target, steps in g.paced_order(
                    [(A, lv(a), S), (B, lv(b), S)], tick * 10.0):
                writes[key] += g.try_paced(key, target, steps, tick * 10.0)
            tick += 1
        assert writes[A] + writes[B] == 10 * C.TOY_WRITES_PER_S
        assert abs(writes[A] - writes[B]) <= 1

    def test_a_long_two_motor_touch_stays_inside_the_budget(self):
        """Two motors on their own wandering levels at the routing tick's
        60 Hz for 70 s -- the 11:28 touch's shape: ~24 step changes/s each.
        The toy gets at most TOY_WRITES_PER_S, and every level still lands."""
        rng = random.Random(1128)
        g = _gate()
        t, writes, lvl = 0.0, 0, {A: 0.4, B: 0.4}
        last_write_at = {}
        while t < 70_000:
            for k in (A, B):
                lvl[k] = min(1.0, max(0.05, lvl[k] + rng.uniform(-0.08, 0.08)))
            for key, target, steps in g.paced_order(
                    [(A, lvl[A], S), (B, lvl[B], S)], t):
                if g.try_paced(key, target, steps, t):
                    writes += 1
                    last_write_at[key] = t
            t += 1000.0 / 60
        assert writes / 70.0 <= C.TOY_WRITES_PER_S + 0.1
        assert writes / 70.0 >= C.TOY_WRITES_PER_S * 0.8     # it isn't starved
        assert min(last_write_at.values()) > 69_000          # both still move

    def test_forgetting_a_toy_forgets_its_budget(self):
        g = _gate()
        g.try_paced(A, lv(10), S, 0.0)
        g.forget_device("Gemini")
        assert g.try_paced(B, lv(10), S, 1.0)
        g.clear()
        assert not g.steps and not g.wanted and not g.last_toy_send_ms

    def test_the_plain_gate_is_unchanged_without_a_budget(self):
        g = FeatureSendGate(1000.0 / C.HAPTIC_MAX_SEND_HZ)
        assert g.try_continuous(A, 0.5, 0.0)
        assert g.try_continuous(B, 0.5, 1.0)            # no toy budget there


# ----------------------------------------------------------------------
# The engine
# ----------------------------------------------------------------------

class _Feature:
    def __init__(self, steps=S):
        self.steps, self.sent = steps, []

    def step_count(self, _output_type):
        return self.steps

    async def _send(self, cmd):
        self.sent.append(cmd)

    def run_output(self, cmd):
        return self._send(cmd)


class _Device:
    name = "Gemini"


class _Client:
    connected = True

    def __init__(self, devices):
        self.devices = devices


async def _nothing():
    return None


def _engine(features):
    eng = haptic_engine.HapticEngine(queue.Queue())
    eng.buttplug_client = _Client({1: _Device()})
    eng.mark_connected(True)
    eng._motor_features["Gemini"] = features
    return eng


def _one_pass(eng, monkeypatch):
    paces = []

    async def nap(seconds):
        paces.append(seconds)
        await asyncio.sleep(0)                  # let the sends run
        raise asyncio.CancelledError

    monkeypatch.setattr(eng, "_nap", nap)
    monkeypatch.setattr(eng, "_poll_device_list", _nothing)
    monkeypatch.setattr(eng, "_poll_device_batteries", _nothing)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(eng.async_worker())
    return paces[0]


class TestEngine:
    def test_the_engine_builds_its_gate_with_the_budget(self):
        eng = haptic_engine.HapticEngine(queue.Queue())
        g = eng._send_gate
        assert g.toy_gap_ms == GAP
        assert g.wobble_hold_ms == HOLD and g.wobble_band == C.TOY_WOBBLE_BAND

    def test_a_toys_motors_share_its_budget_in_the_worker(self, monkeypatch):
        one, two = _Feature(), _Feature()
        eng = _engine([("vibrate", OutputType.VIBRATE, one),
                       ("vibrate", OutputType.VIBRATE, two)])
        eng.update_target("Gemini", 0, 0.5)
        eng.update_target("Gemini", 1, 0.6)
        pace = _one_pass(eng, monkeypatch)
        # one write this pass; the other waits, so the worker keeps passing
        assert [c.value for c in one.sent] == [0.5] and two.sent == []
        assert pace == C.HAPTIC_POLL_RATE

    def test_a_feature_without_steps_keeps_the_plain_path(self, monkeypatch):
        class NoSteps(_Feature):
            def step_count(self, _output_type):
                return None
        one, two = NoSteps(), NoSteps()
        eng = _engine([("vibrate", OutputType.VIBRATE, one),
                       ("vibrate", OutputType.VIBRATE, two)])
        eng.update_target("Gemini", 0, 0.5)
        eng.update_target("Gemini", 1, 0.6)
        _one_pass(eng, monkeypatch)
        assert len(one.sent) == 1 and len(two.sent) == 1

    def test_leds_keep_the_plain_path(self):
        assert "led" not in C.PACED_KINDS
        assert {"vibrate", "rotate", "oscillate", "constrict"} <= C.PACED_KINDS
        assert not (C.PACED_KINDS & haptic_engine.LINEAR_KINDS)

    def test_how_long_since_a_toy_buzzed(self, monkeypatch):
        now = [100.0]
        monkeypatch.setattr(haptic_engine.time, "monotonic", lambda: now[0])
        eng = _engine([("vibrate", OutputType.VIBRATE, _Feature())])
        assert eng.seconds_since_toys_buzzed() is None      # never this launch
        eng.update_target("Gemini", 0, 0.4)
        now[0] = 160.0
        assert eng.seconds_since_toys_buzzed() == 0.0       # buzzing now
        eng.update_target("Gemini", 0, 0.0)
        now[0] = 163.0
        assert eng.seconds_since_toys_buzzed() == pytest.approx(3.0)

    def test_a_level_left_on_a_toy_that_is_gone_doesnt_count(self, monkeypatch):
        now = [100.0]
        monkeypatch.setattr(haptic_engine.time, "monotonic", lambda: now[0])
        eng = _engine([("vibrate", OutputType.VIBRATE, _Feature())])
        eng.update_target("Domi", 0, 0.7)                    # not connected
        now[0] = 110.0
        assert eng.seconds_since_toys_buzzed() == pytest.approx(10.0)
        eng.buttplug_client = _Client({})
        assert eng.seconds_since_toys_buzzed() is None


# ----------------------------------------------------------------------
# The background toy scan
# ----------------------------------------------------------------------

class _ScanEngine:
    def __init__(self, names=("Gemini",), age=None):
        self.names, self.age = list(names), age
        self.is_connected = True

    def list_connected_device_names(self):
        return list(self.names)

    def seconds_since_toys_buzzed(self):
        return self.age


def _facade(engine):
    from controllers.intiface_facade import IntifaceFacade

    class Host(IntifaceFacade):
        def get_app_setting(self, key, default=None):
            return default

    h = Host.__new__(Host)
    h.haptic_engine = engine
    return h


class TestScanWaits:
    def test_a_buzzing_toy_holds_the_scan(self):
        assert _facade(_ScanEngine(age=0.0))._toy_scan_waits(30.0)

    def test_it_waits_out_a_short_pause_too(self):
        h = _facade(_ScanEngine(age=C.TOY_SCAN_QUIET_S - 1))
        assert h._toy_scan_waits(30.0)
        h.haptic_engine.age = C.TOY_SCAN_QUIET_S
        assert not h._toy_scan_waits(30.0)

    def test_never_buzzed_never_holds(self):
        assert not _facade(_ScanEngine(age=None))._toy_scan_waits(30.0)

    def test_no_toy_never_holds(self):
        assert not _facade(_ScanEngine(names=(), age=0.0))._toy_scan_waits(30.0)

    def test_never_longer_than_the_max_gap(self):
        h = _facade(_ScanEngine(age=0.0))
        assert not h._toy_scan_waits(C.TOY_SCAN_MAX_GAP_S)

    def test_a_toy_that_dropped_is_searched_for_while_another_buzzes(self):
        h = _facade(_ScanEngine(names=("Gemini", "Domi"), age=0.0))
        assert h._toy_scan_waits(30.0)
        h.haptic_engine.names = ["Domi"]                     # the Gemini drops
        assert not h._toy_scan_waits(30.0)
        h.haptic_engine.names = ["Domi", "Gemini"]           # and is back
        assert h._toy_scan_waits(30.0)

    def _run(self, monkeypatch, h, until):
        import controllers.intiface_facade as mod
        h.auto_refresh_enabled = True
        scans, ticks, seen = [], [0], []

        async def fake_scan():
            scans.append(ticks[0])

        async def fake_sleep(_s):
            ticks[0] += 1
            until(h, ticks[0])
            seen.append(h.get_toy_scan_status())

        h._async_start_scanning = fake_scan
        monkeypatch.setattr(mod.asyncio, "sleep", fake_sleep)
        asyncio.run(h._async_auto_refresh_loop())
        return scans, seen

    def test_the_loop_scans_once_the_toys_pause(self, monkeypatch):
        h = _facade(_ScanEngine(age=0.0))

        def until(h, tick):
            if tick == 45:
                h.haptic_engine.age = C.TOY_SCAN_QUIET_S     # quiet long enough
            if tick >= 50:
                h.auto_refresh_enabled = False
        scans, seen = self._run(monkeypatch, h, until)
        due = int(C.AUTO_REFRESH_RATE_S)
        assert scans == [45]                                  # not at 30
        assert seen[due]["waiting"] and seen[due]["next_in"] is None
        assert not seen[-1]["waiting"]

    def test_scan_now_scans_while_a_toy_buzzes(self, monkeypatch):
        h = _facade(_ScanEngine(age=0.0))

        def until(h, tick):
            if tick == 35:
                h._toy_scan_now = True
            if tick >= 37:
                h.auto_refresh_enabled = False
        scans, _seen = self._run(monkeypatch, h, until)
        assert scans == [35]

    def test_a_long_session_still_scans_now_and_then(self, monkeypatch):
        h = _facade(_ScanEngine(age=0.0))

        def until(h, tick):
            if tick >= C.TOY_SCAN_MAX_GAP_S + 5:
                h.auto_refresh_enabled = False
        scans, _seen = self._run(monkeypatch, h, until)
        assert scans == [int(C.TOY_SCAN_MAX_GAP_S)]
