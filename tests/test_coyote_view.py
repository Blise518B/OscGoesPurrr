"""Widget tests for the Coyote page: it builds against the facade alone,
its pills and lines say each state, an empty slot shows only where a Coyote
comes from, the test is a box of its own that plays only while its button
is held (Blise's ask, 2026-12-16: the test apart from the settings), Set up
shows one channel at a time and plays nothing, a channel plays from any
number of avatar parameters, each a Float or a Bool with that kind's own
settings (Blise's ask, 2026-12-21), every setting is a slider
(never a spin box) that reaches the controller in the right shape, raising
a limit up or down -- all the way to the Coyote's 200 -- is set at once (no
hard limit, Blise's call 2026-12-21), and it sits in the sidebar with
its own icon behind its feature switch.

Runs headless; the backend itself needs a Coyote, so this is the one
automated check on the Qt wiring."""

import sys

import pytest

from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QVBoxLayout, QWidget

import coyote_limits as limits
from ui import page_steps
from ui.views.coyote import (CoyoteMixin, found_text, link_text, live_text, signal_text,
                             slot_text)
from ui.views.device_frame import DeviceFrameMixin
from ui.views.pishock_cards import ValueSlider

ADDR = "AA:00:00:00:00:01"


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


def _src(sid="p1", **over):
    src = {"id": sid, "parameter": "", "kind": "float", "threshold": 0.0, "gain": 1.0,
           "level": 100, "mode": "hold", "burst_s": 1.0}
    src.update(over)
    return src


def _channel(**over):
    ch = {"limit": 100, "hz": 100, "rise_s": 1.0, "frequency_balance": 160,
          "intensity_balance": 0, "enabled": False, "sources": [],
          "strength": 0, "want": None, "zeroing": False}
    ch.update(over)
    return ch


def _slot(i, connected=False, address="", **over):
    s = {"slot": i, "address": address, "name": "47L121000" if connected else "",
         "connected": connected, "battery": 80 if connected else None,
         "feedback": connected, "channels": {"A": _channel(), "B": _channel()}}
    s.update(over)
    return s


def _status(**over):
    st = {"feature": True, "available": True, "connected": True, "wanted": True,
          "paused": False, "scanning": False, "last_error": "", "auto_connect": False,
          "antistuck": {"enabled": True, "active_s": 1, "peaked_s": 10},
          "slots": [_slot(0, True, ADDR), _slot(1)], "found": [], "output_off": False}
    st.update(over)
    return st


class FakeController:
    def __init__(self, **status):
        self.status = _status(**status)
        self.calls = []
        self.found = None
        self.testing = False

    def get_coyote_status(self):
        return self.status

    def get_coyote_live(self):
        return [{c: {"strength": 0.42, "level": 0.4, "out": 37.0, "testing": self.testing,
                     "sources": {"p1": {"value": 0.42, "level": 0.42},
                                 "p2": {"value": 1.0, "level": 0.8}}}
                 for c in limits.CHANNELS} for _ in range(limits.SLOTS)]

    def get_coyote_sources_found(self, slot, channel):
        return {x["id"]: self.found for x in self._sources(slot, channel)}

    def _sources(self, slot, channel):
        return self.status["slots"][slot]["channels"][channel]["sources"]

    def coyote_add_source(self, slot, channel, parameter=""):
        self.calls.append(("coyote_add_source", slot, channel))
        taken = {x["id"] for x in self._sources(slot, channel)}
        sid = next(f"p{i}" for i in range(1, 99) if f"p{i}" not in taken)
        self._sources(slot, channel).append(_src(sid, parameter=parameter))
        self.status["slots"][slot]["channels"][channel]["enabled"] = True
        return sid

    def set_coyote_source(self, slot, channel, sid, changes, guess_kind=False):
        self.calls.append(("set_coyote_source", slot, channel, sid, dict(changes), guess_kind))
        for src in self._sources(slot, channel):
            if src["id"] == sid:
                src.update(changes)

    def coyote_remove_source(self, slot, channel, sid):
        self.calls.append(("coyote_remove_source", slot, channel, sid))
        ch = self.status["slots"][slot]["channels"][channel]
        ch["sources"] = [x for x in ch["sources"] if x["id"] != sid]

    def get_device_connected_param(self, slot):
        return (True, f"OGP/{slot}Connected")

    def set_coyote_channel(self, slot, channel, changes):
        self.calls.append(("set_coyote_channel", slot, channel, dict(changes)))
        self.status["slots"][slot]["channels"][channel].update(changes)

    def coyote_stop_all(self):
        self.calls.append(("coyote_stop_all",))
        self.status["paused"] = True

    def coyote_resume(self):
        self.calls.append(("coyote_resume",))
        self.status["paused"] = False

    def coyote_feel(self, slot, channel, on):
        self.calls.append(("coyote_feel", slot, channel, on))
        self.testing = bool(on)
        return True

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: self.calls.append((name,) + a)


class _Host(CoyoteMixin, DeviceFrameMixin):
    def __init__(self, controller):
        self.controller = controller
        self.window = QWidget()
        self.views = {}
        self._build_coyote_view(QVBoxLayout(self.window))

    def _repolish(self, w):
        w.style().unpolish(w)
        w.style().polish(w)


def page(**status):
    return _Host(FakeController(**status))


def page_with(*sources, slot=0, channel="A", **status):
    """A page whose one channel already plays from `sources`."""
    c = FakeController(**status)
    c.status["slots"][slot]["channels"][channel].update(enabled=True, sources=list(sources))
    return _Host(c)


# --- what the link says --------------------------------------------------------

def test_connected_counts_the_coyotes():
    assert link_text(_status())[:2] == ("1 connected", "ok")
    two = _status(slots=[_slot(0, True, ADDR), _slot(1, True, "BB")])
    assert link_text(two)[:2] == ("2 connected", "ok")


def test_a_remembered_coyote_that_is_missing_is_said():
    st = _status(slots=[_slot(0, True, ADDR), _slot(1, False, "BB")])
    assert "isn't in reach" in link_text(st)[2]


def test_no_bluetooth():
    text, tone, line = link_text(_status(available=False, connected=False,
                                         slots=[_slot(0), _slot(1)],
                                         last_error="bleak is not installed"))
    assert (text, tone) == ("Bluetooth unavailable", "err")
    assert line == "bleak is not installed"


def test_looking_waiting_not_connected():
    none = [_slot(0), _slot(1)]
    assert link_text(_status(slots=none, scanning=True))[:2] == ("Looking…", "run")
    text, tone, line = link_text(_status(slots=none))
    assert (text, tone) == ("Waiting for a Coyote", "run") and "DG-Lab app" in line
    assert link_text(_status(slots=none, wanted=False))[:2] == ("Not connected", "off")


def test_waiting_and_an_empty_slot_say_how_to_show_the_name():
    from coyote_protocol import HIDDEN_NAME_HINT
    none = [_slot(0), _slot(1)]
    assert HIDDEN_NAME_HINT in link_text(_status(slots=none))[2]
    assert HIDDEN_NAME_HINT in slot_text(_slot(1))[2]
    # an error from the engine is shown as it is (it carries the hint itself)
    assert link_text(_status(slots=none, last_error="No Coyote found."))[2] == "No Coyote found."


def test_stopped_says_the_strength_is_zero():
    text, tone, line = link_text(_status(paused=True))
    assert (text, tone) == ("Stopped", "warn") and "0" in line


def test_off_is_said_while_connected():
    assert "Off" in link_text(_status(output_off=True))[2]


def test_found_coyotes_ask_to_be_picked():
    none = [_slot(0), _slot(1)]
    found = [{"address": "D7", "name": "47L121000", "rssi": -50}]
    text, tone, line = link_text(_status(slots=none, found=found))
    assert (text, tone) == ("Pick your Coyote", "run") and "never takes one" in line


def test_a_slot_says_what_it_holds():
    # the battery is in the header's pill, no line of its own
    assert slot_text(_slot(0, True, ADDR)) == ("Connected · 80 %", "ok", "")
    assert slot_text(_slot(0, True, ADDR, battery=None))[0] == "Connected"
    silent = slot_text(_slot(0, True, ADDR, feedback=False))[2]
    assert "hasn't answered" in silent and "nothing plays" in silent
    assert slot_text(_slot(0, False, ADDR))[:2] == ("Not found", "warn")
    assert slot_text(_slot(1))[:2] == ("Empty", "idle")
    assert "pick" in slot_text(_slot(1))[2]


def test_how_near_a_found_coyote_is():
    assert signal_text(-40) == "right here"
    assert signal_text(-65) == "near"
    assert signal_text(-90) == "far away"
    assert signal_text(None) == "" and signal_text("x") == ""
    assert found_text({"address": "D7:0E", "rssi": -58}) == "D7:0E · near (-58 dBm)"
    assert found_text({"address": "D7:0E", "rssi": None}) == "D7:0E"


def test_right_now():
    live = {"strength": 0.42, "out": 37.0, "testing": False}
    assert live_text(_channel(strength=20), live, False) == "Not connected"
    assert "to 0" in live_text(_channel(zeroing=True), live, True)
    assert "strength is 0" in live_text(_channel(strength=0), live, True)
    line = live_text(_channel(strength=20), live, True)
    assert "Avatar 42 %" in line and "37 %" in line and "20" in line
    assert live_text(_channel(strength=20), dict(live, testing=True), True).startswith("Feel it")


# --- the page --------------------------------------------------------------------

def test_it_builds_and_fills_in(qapp):
    h = page()
    assert h._coyote_pill.text() == "1 connected"
    assert h._coyote_slot[0]["pill"].text() == "Connected · 80 %"
    assert h._coyote_slot[1]["pill"].isHidden()       # an empty slot's line says it
    assert set(h._coyote_ch) == {(0, "A"), (0, "B"), (1, "A"), (1, "B")}


def test_an_empty_slot_shows_only_where_a_coyote_comes_from(qapp):
    h = page()
    assert all(not c.isHidden() for c in h._coyote_slot[0]["cards"])
    assert all(c.isHidden() for c in h._coyote_slot[1]["cards"])
    assert h._coyote_slot[1]["forget"].isHidden()
    assert "press Connect" in h._coyote_slot[1]["info"].text()
    # a remembered one that isn't there keeps its settings on screen
    h.controller.status["slots"][1] = _slot(1, False, "BB")
    h.refresh_coyote_status()
    assert all(not c.isHidden() for c in h._coyote_slot[1]["cards"])
    assert not h._coyote_slot[1]["forget"].isHidden()


def test_a_found_coyote_is_offered_for_each_free_slot(qapp):
    other = "D7:0E:91:3C:5F:12"
    h = page(found=[{"address": other, "name": "47L121000", "rssi": -58}])
    assert not h._coyote_found.isHidden()
    assert set(h._coyote_use_btns) == {(other, 1)}        # slot 1 is taken
    h._coyote_use_btns[(other, 1)].click()
    assert h.controller.calls[-1] == ("coyote_use", other, 1)


def test_two_found_and_two_free_slots(qapp):
    found = [{"address": "A1", "name": "47L121000", "rssi": -40},
             {"address": "B2", "name": "47L121000", "rssi": -80}]
    h = page(slots=[_slot(0), _slot(1)], found=found, connected=False)
    assert set(h._coyote_use_btns) == {("A1", 0), ("A1", 1), ("B2", 0), ("B2", 1)}
    assert h._coyote_use_btns[("B2", 0)].text() == "Use as Coyote 1"
    h._coyote_use_btns[("B2", 0)].click()
    assert h.controller.calls[-1] == ("coyote_use", "B2", 0)


def test_nothing_found_shows_no_list_and_full_slots_offer_nothing(qapp):
    h = page()
    assert h._coyote_found.isHidden()
    both = [_slot(0, True, ADDR), _slot(1, True, "BB")]
    h.controller.status.update(slots=both, found=[{"address": "C3", "rssi": -50}])
    h.refresh_coyote_status()
    assert not h._coyote_found.isHidden() and h._coyote_use_btns == {}


def test_the_found_list_is_only_rebuilt_when_it_changes(qapp):
    other = "D7:0E:91:3C:5F:12"
    h = page(found=[{"address": other, "name": "47L121000", "rssi": -58}])
    button = h._coyote_use_btns[(other, 1)]
    h.refresh_coyote_status()                   # the 1 s tick: nothing changed
    assert h._coyote_use_btns[(other, 1)] is button
    h.controller.status["found"] = []
    h.refresh_coyote_status()
    assert h._coyote_found.isHidden() and h._coyote_use_btns == {}


def test_a_row_never_changes_places_because_the_signal_moved(qapp):
    """Two Coyotes a few dB apart trade places in the scan from one look to
    the next. The rows stay in address order and the buttons stay the same
    widgets, so a click on its way lands on the Coyote it was aimed at."""
    from PySide6.QtWidgets import QLabel
    first = [{"address": "A1", "name": "47L121000", "rssi": -60},
             {"address": "B2", "name": "47L121000", "rssi": -63}]
    h = page(slots=[_slot(0), _slot(1)], found=first, connected=False)

    def rows():
        return [w.text() for w in h._coyote_found.findChildren(QLabel)
                if w.objectName() == "cardValue" and not w.isHidden()]
    assert [r.split(" ")[0] for r in rows()] == ["A1", "B2"]
    aimed = h._coyote_use_btns[("A1", 0)]
    # the next look: B2 is the stronger one now, and listed first by the scan
    h.controller.status["found"] = [{"address": "B2", "name": "47L121000", "rssi": -50},
                                    {"address": "A1", "name": "47L121000", "rssi": -80}]
    h.refresh_coyote_status()
    assert [r.split(" ")[0] for r in rows()] == ["A1", "B2"]
    assert h._coyote_use_btns[("A1", 0)] is aimed
    assert "far away" in rows()[0] and "right here" in rows()[1]      # the words follow
    aimed.click()
    assert h.controller.calls[-1] == ("coyote_use", "A1", 0)


def test_strength_and_feel_it_wait_for_the_coyote_to_say_zero(qapp):
    h = page()
    ch = h.controller.status["slots"][0]["channels"]["A"]
    ch.update(zeroing=True, strength=None)
    h.refresh_coyote_status()
    assert not h._coyote_ch[(0, "A")]["strength"].isEnabled()
    assert not h._coyote_ch[(0, "A")]["feel"].isEnabled()
    assert h._coyote_ch[(0, "B")]["feel"].isEnabled()        # B has answered
    ch.update(zeroing=False, strength=0)
    h.refresh_coyote_status()
    assert h._coyote_ch[(0, "A")]["strength"].isEnabled()
    assert h._coyote_ch[(0, "A")]["feel"].isEnabled()


def test_no_spin_boxes(qapp):
    assert not page().window.findChildren(QAbstractSpinBox)


def test_the_strength_shows_what_the_device_reports(qapp):
    h = page()
    h.controller.status["slots"][0]["channels"]["A"]["strength"] = 23
    h.refresh_coyote_status()
    assert h._coyote_ch[(0, "A")]["strength"].value() == 23
    # ...or what was asked for while it climbs
    h.controller.status["slots"][0]["channels"]["A"]["want"] = 40
    h.refresh_coyote_status()
    assert h._coyote_ch[(0, "A")]["strength"].value() == 40


def test_minus_and_plus_ask_the_device_for_one_step(qapp):
    h = page()
    h.controller.status["slots"][0]["channels"]["B"]["strength"] = 11
    h.refresh_coyote_status()
    w = h._coyote_ch[(0, "B")]["strength"]
    w.plus.click()
    assert h.controller.calls[-1] == ("coyote_set_strength", 0, "B", 12)
    assert w.number.text() == "12"
    w.minus.click()
    w.minus.click()
    assert h.controller.calls[-1] == ("coyote_set_strength", 0, "B", 10)


def test_the_strength_stops_at_the_limit_and_at_zero(qapp):
    h = page()
    ch = h.controller.status["slots"][0]["channels"]["A"]
    ch.update(limit=20, strength=20)
    h.refresh_coyote_status()
    w = h._coyote_ch[(0, "A")]["strength"]
    assert w.of.text() == "of 20"
    before = list(h.controller.calls)
    w.plus.click()                              # already at the limit
    assert h.controller.calls == before and w.value() == 20
    ch.update(strength=0)
    h.refresh_coyote_status()
    w.minus.click()                             # already at 0
    assert h.controller.calls == before and w.value() == 0


def test_minus_and_plus_repeat_while_held(qapp):
    w = page()._coyote_ch[(0, "A")]["strength"]
    assert w.plus.autoRepeat() and w.minus.autoRepeat()


def test_strength_and_feel_it_are_greyed_without_a_device_or_while_stopped(qapp):
    h = page()
    assert h._coyote_ch[(0, "A")]["strength"].isEnabled()
    assert not h._coyote_ch[(1, "A")]["strength"].isEnabled()
    assert not h._coyote_ch[(1, "A")]["feel"].isEnabled()
    h.controller.status["paused"] = True
    h.refresh_coyote_status()
    assert not h._coyote_ch[(0, "A")]["strength"].isEnabled()
    assert not h._coyote_ch[(0, "A")]["feel"].isEnabled()


def test_a_value_reaches_the_controller_in_the_right_shape(qapp):
    h = page()
    w = h._coyote_ch[(0, "A")]
    for key, value, expect in (("hz", 20, 20), ("rise_s", 2.5, 2.5),
                               ("frequency_balance", 200, 200)):
        w[key].slider.setValue(w[key]._to_slider(value))
        w[key].flush()
        call = h.controller.calls[-1]
        assert call[:3] == ("set_coyote_channel", 0, "A")
        assert call[3] == {key: expect}
        assert type(call[3][key]) is type(expect)


def test_a_parameters_value_reaches_the_controller_in_the_right_shape(qapp):
    h = page_with(_src("p1"), _src("p2", kind="bool", mode="burst"))
    src = h._coyote_ch[(0, "A")]["src"]
    for sid, key, value, expect in (("p1", "threshold", 0.25, 0.25), ("p1", "gain", 2.0, 2.0),
                                    ("p2", "level", 60, 60), ("p2", "burst_s", 0.5, 0.5)):
        s = src[sid]
        s[key].slider.setValue(s[key]._to_slider(value))
        s[key].flush()
        call = h.controller.calls[-1]
        assert call[:4] == ("set_coyote_source", 0, "A", sid)
        assert call[4] == {key: expect}
        assert type(call[4][key]) is type(expect)


def test_lowering_a_limit_is_done_at_once(qapp):
    h = page()
    w = h._coyote_ch[(0, "A")]
    w["limit"].slider.setValue(w["limit"]._to_slider(40))
    w["limit"].flush()
    assert h.controller.calls[-1] == ("set_coyote_channel", 0, "A", {"limit": 40})


def test_raising_a_limit_to_the_full_200_is_done_at_once(qapp):
    """No hard limit and no question (Blise's call, 2026-12-21)."""
    h = page()
    h.controller.status["slots"][0]["channels"]["B"]["limit"] = 20
    h.refresh_coyote_status()
    w = h._coyote_ch[(0, "B")]
    assert w["limit"].value() == 20
    w["limit"].slider.setValue(w["limit"]._to_slider(limits.ABS_MAX_STRENGTH))
    w["limit"].flush()
    assert h.controller.calls[-1] == ("set_coyote_channel", 0, "B", {"limit": 200})
    assert w["limit"].value() == 200
    assert w["strength"].of.text() == "of 200"      # the − / + reach it too
    assert "ask" not in w and not hasattr(h, "_on_coyote_limit_answer")


def test_a_new_channel_starts_with_no_limit():
    assert limits.default("limit") == limits.ABS_MAX_STRENGTH == 200


def test_the_test_plays_only_while_held(qapp):
    h = page()
    w = h._coyote_ch[(0, "A")]
    w["feel"].pressed.emit()
    assert h.controller.calls[-1] == ("coyote_feel", 0, "A", True)
    assert w["feel"].text() == "Playing… let go to stop"
    assert w["feel"].property("held") is True
    w["feel"].released.emit()
    assert h.controller.calls[-1] == ("coyote_feel", 0, "A", False)
    assert w["feel"].text() == "Hold to feel"
    assert w["feel"].property("held") is False


def test_a_click_is_a_short_hold_not_a_switch(qapp):
    """A click must never leave it playing: down plays, up stops."""
    h = page()
    w = h._coyote_ch[(0, "B")]
    w["feel"].click()
    feel = [c for c in h.controller.calls if c[0] == "coyote_feel"]
    assert feel == [("coyote_feel", 0, "B", True), ("coyote_feel", 0, "B", False)]
    assert w["feel"].text() == "Hold to feel"


def test_the_test_is_a_box_of_its_own(qapp):
    """It sits in its own frame (styled in the warning colour), apart from
    Set up, which plays nothing."""
    from PySide6.QtWidgets import QFrame
    h = page()
    w = h._coyote_ch[(0, "A")]
    box = w["feel"].parentWidget()
    assert isinstance(box, QFrame) and box.objectName() == "coyoteTest"
    assert not w["body"].isAncestorOf(w["feel"])
    for key in ("add", "limit", "hz", "frequency_balance"):
        assert w["body"].isAncestorOf(w[key])
    h = page_with(_src("p1"))
    w = h._coyote_ch[(0, "A")]
    for key in ("param", "threshold", "meter", "card"):
        assert w["body"].isAncestorOf(w["src"]["p1"][key])


def test_set_up_shows_one_channel_at_a_time(qapp):
    h = page()
    h.window.show()
    try:
        ws = h._coyote_slot[0]
        a, b = h._coyote_ch[(0, "A")]["body"], h._coyote_ch[(0, "B")]["body"]
        assert not a.isHidden() and b.isHidden()
        ws["seg"].button(1).click()
        assert a.isHidden() and not b.isHidden()
        assert ws["shown"] == "B"
        ws["seg"].button(0).click()
        assert not a.isHidden() and b.isHidden()
    finally:
        h.window.hide()


def test_a_channels_controls_stay_its_own_with_the_other_shown(qapp):
    """Ctrl+Z moves the control a step was made with. With B shown by then
    (A | B), A's control still writes to A."""
    c = FakeController()
    for channel in limits.CHANNELS:
        c.status["slots"][0]["channels"][channel].update(enabled=True, sources=[_src("p1")])
    h = _Host(c)
    w = h._coyote_ch[(0, "A")]
    sliders = {k: v for k, v in w.items() if isinstance(v, ValueSlider)}
    of_source = {k: v for k, v in w["src"]["p1"].items() if isinstance(v, ValueSlider)}
    assert {"limit", "hz", "rise_s"} <= set(sliders) and {"threshold", "gain"} <= set(of_source)
    h._coyote_slot[0]["seg"].button(1).click()
    assert h._coyote_slot[0]["shown"] == "B"
    c.calls.clear()
    for v in (*sliders.values(), *of_source.values()):
        v.slider.setValue(v.slider.value() + (1 if v.slider.value() < v.slider.maximum() else -1))
        v.flush()
    assert len(c.calls) == len(sliders) + len(of_source)
    assert {call[1:3] for call in c.calls} == {(0, "A")}
    assert all(h._coyote_ch[(0, "A")][k] is v for k, v in sliders.items())


def test_advanced_is_folded_until_asked(qapp):
    h = page()
    w = h._coyote_ch[(0, "A")]
    assert w["adv"].isHidden() and w["adv_btn"].text() == "Show"
    w["adv_btn"].click()
    assert not w["adv"].isHidden() and w["adv_btn"].text() == "Hide"
    assert w["adv"].isAncestorOf(w["frequency_balance"])
    w["adv_btn"].click()
    assert w["adv"].isHidden()


def test_the_meters_follow_what_plays_and_each_parameter(qapp):
    h = page_with(_src("p1"), _src("p2", kind="bool"))
    h._refresh_coyote_live()
    w = h._coyote_ch[(0, "A")]
    assert w["meter"].value() == 37             # out, 0..100
    assert w["src"]["p1"]["meter"].value() == 42     # what came in, 0.42
    assert w["src"]["p2"]["meter"].value() == 100    # a Bool that is on
    assert h._coyote_ch[(1, "A")]["meter"].value() == 0      # not connected


def test_what_you_use_every_time_comes_first(qapp):
    """Blise's ask, 2026-12-21: the link, then each Coyote with Right now
    over Set up, and what is set once -- connecting at start, anti-stuck,
    Tell VRChat -- in a frame at the bottom."""
    from PySide6.QtWidgets import QFrame, QLabel
    h = page()
    lay = h.window.layout()
    frames = [lay.itemAt(i).widget() for i in range(lay.count())
              if isinstance(lay.itemAt(i).widget(), QFrame)
              and lay.itemAt(i).widget().objectName() == "paramCat"]
    titles = [f.findChild(QLabel, "paramCatTitle").text() for f in frames]
    assert titles == ["DG-Lab Coyote", "Coyote 1", "Coyote 2", "Coyote settings"]
    first, last = frames[0], frames[-1]
    assert first.isAncestorOf(h._coyote_connect_btn)
    # the big Stop is above all of them, in the Beta bar
    assert not first.isAncestorOf(h._coyote_stop_btn)
    assert lay.itemAt(0).widget() is h._pinned_tops["Coyote"]
    for w in (h._coyote_auto, h._coyote_antistuck):
        assert last.isAncestorOf(w) and not first.isAncestorOf(w)
    # Right now over Set up, in that order, each the frame's full width
    live, setup = h._coyote_slot[0]["cards"]
    root = frames[1].layout()
    order = [root.indexOf(live), root.indexOf(setup)]
    assert -1 not in order and order[0] < order[1]


def test_set_up_has_two_columns(qapp):
    """What plays it on the left; how it feels, the limit and Advanced on
    the right."""
    h = page_with(_src("p1"))
    h.window.resize(1100, 1600)
    h.window.show()
    try:
        w = h._coyote_ch[(0, "A")]
        s = w["src"]["p1"]
        x = lambda wid: wid.mapTo(w["body"], wid.rect().topLeft()).x()
        for left in (w["on"], s["param"], s["threshold"], s["gain"]):
            for right in ("hz", "rise_s", "limit"):
                assert x(left) < x(w[right]), right
    finally:
        h.window.hide()


def test_each_coyote_has_stop_all_in_its_header(qapp):
    h = page()
    stop = h._coyote_slot[0]["stop"]
    assert not stop.isHidden() and stop.text() == "Stop all"
    assert h._coyote_slot[1]["stop"].isHidden()       # no Coyote in slot 2
    stop.click()
    assert h.controller.calls[-1] == ("coyote_stop_all",)
    assert stop.text() == "Resume" and h._coyote_stop_btn.text() == "Resume"
    stop.click()
    assert h.controller.calls[-1] == ("coyote_resume",)
    assert stop.text() == "Stop all"


def test_swap_only_shows_with_a_coyote_in_each_slot(qapp):
    h = page()
    assert h._coyote_swap_btn.isHidden()             # one Coyote: nothing to swap
    h.controller.status["slots"][1] = _slot(1, False, "BB")
    h.refresh_coyote_status()
    assert not h._coyote_swap_btn.isHidden()


def test_stop_and_resume(qapp):
    from ui.views.coyote import BETA_LINE, BETA_STOPPED
    h = page()
    h._coyote_stop_btn.click()
    assert h.controller.calls[-1] == ("coyote_stop_all",)
    assert h._coyote_stop_btn.text() == "Resume"
    assert h._coyote_stop_btn.property("paused") == "true"
    assert h._coyote_beta_line.text() == BETA_STOPPED
    h._coyote_stop_btn.click()
    assert h.controller.calls[-1] == ("coyote_resume",)
    assert h._coyote_stop_btn.text() == "Stop"
    assert h._coyote_stop_btn.property("paused") == "false"
    assert h._coyote_beta_line.text() == BETA_LINE


def test_the_beta_bar_says_test_carefully_with_the_big_stop(qapp):
    """Blise's ask, 2026-12-21: released as a beta friends test first --
    "test carefully", with a big stop button at the top of the page."""
    from PySide6.QtWidgets import QLabel
    h = page()
    bar = h._pinned_tops["Coyote"]
    texts = [l.text() for l in bar.findChildren(QLabel)]
    assert "BETA" in texts and any("test carefully" in t for t in texts)
    assert bar.isAncestorOf(h._coyote_stop_btn)
    assert h._coyote_stop_btn.objectName() == "coyoteBigStop"
    # big: taller and wider than every other button on the page
    from PySide6.QtWidgets import QPushButton
    from ui.theme_params import params_qss
    h.window.setStyleSheet(params_qss("neon", _qss_vars()))
    h.window.resize(1100, 1600)
    h.window.show()
    try:
        stop = h._coyote_stop_btn
        others = [b for b in h.window.findChildren(QPushButton)
                  if b is not stop and b.isVisible()]
        assert stop.height() >= 44
        assert all(stop.height() > b.height() for b in others)
    finally:
        h.window.hide()


def _qss_vars():
    """The colour names the page's style sheet uses, any colour."""
    from collections import defaultdict
    return defaultdict(lambda: "#808080", r_btn="6")


def test_the_beta_bar_stays_at_the_top_while_the_page_scrolls(qapp):
    """The window pins it above the page (ui_components._wrap_page): it
    leaves the page and stays put however far the page is scrolled."""
    from PySide6.QtWidgets import QFrame
    from ui.pinned_scroll import PinnedScrollArea
    h = page()
    bar = h._pinned_tops["Coyote"]
    area = PinnedScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.NoFrame)
    area.setWidget(h.window)
    h.window.layout().removeWidget(bar)
    area.pin_top(bar)
    area.resize(900, 500)
    area.show()
    try:
        QApplication.processEvents()
        assert bar.parent() is area and not h.window.isAncestorOf(bar)
        assert bar.isVisible() and bar.y() == 0
        assert area.viewportMargins().top() == bar.height() > 0
        assert area.viewport().y() >= bar.height()      # the page starts under it
        bar_at = bar.mapTo(area, bar.rect().topLeft())
        area.verticalScrollBar().setValue(area.verticalScrollBar().maximum())
        QApplication.processEvents()
        assert area.verticalScrollBar().value() > 0
        assert bar.mapTo(area, bar.rect().topLeft()) == bar_at
        # it spans the page up to the scroll bar, never over it
        assert bar.width() == area.viewport().geometry().right() + 1
    finally:
        area.hide()


def test_the_window_pins_a_page_s_registered_bar():
    import inspect
    import ui_components
    src = inspect.getsource(ui_components.OscGoesPurrrUI._wrap_page)
    assert 'getattr(self, "_pinned_tops", {}).get(name)' in src
    assert "scroll.pin_top(top)" in src


def test_connect_let_go_forget_swap(qapp):
    h = page()
    h._coyote_connect_btn.click()
    h._coyote_release_btn.click()
    h._coyote_slot[0]["forget"].click()
    h._coyote_swap_btn.click()
    names = [c[0] for c in h.controller.calls]
    assert names == ["coyote_connect_now", "coyote_disconnect", "coyote_forget",
                     "coyote_swap_slots"]
    assert h.controller.calls[2] == ("coyote_forget", 0)


def test_a_typed_parameter_is_saved_bare_and_keeps_its_kind(qapp):
    h = page_with(_src("p1"), channel="B")
    s = h._coyote_ch[(0, "B")]["src"]["p1"]
    s["param"].setText("/avatar/parameters/Contact/Thigh")
    s["param"].editingFinished.emit()
    assert h.controller.calls[-1] == ("set_coyote_source", 0, "B", "p1",
                                      {"parameter": "Contact/Thigh"}, False)


def test_a_picked_parameter_sets_its_kind_from_the_avatar(qapp, monkeypatch):
    from ui.views import coyote as view
    monkeypatch.setattr(view, "open_osc_variable_picker",
                        lambda parent, on_pick, **kw: on_pick("/avatar/parameters/Boop/Nose"))
    h = page_with(_src("p1"))
    h._pick_coyote_parameter(0, "A", "p1")
    assert ("set_coyote_source", 0, "A", "p1", {"parameter": "Boop/Nose"}, True) \
        in h.controller.calls


def test_the_found_pill_says_whether_the_avatar_has_it(qapp):
    h = page_with(_src("p1", parameter="Contact/Thigh"))
    s = h._coyote_ch[(0, "A")]["src"]["p1"]
    assert s["check"].isHidden()
    h.controller.found = False
    h.refresh_coyote_status()
    assert not s["check"].isHidden() and s["check"].text() == "Not on your avatar"
    h.controller.found = True
    h.refresh_coyote_status()
    assert s["check"].text() == "On your avatar"


def test_with_no_parameter_it_says_how_to_add_one(qapp):
    h = page()
    w = h._coyote_ch[(0, "A")]
    assert not w["none"].isHidden() and w["src"] == {}
    w["add"].click()
    assert h.controller.calls[-1] == ("coyote_add_source", 0, "A")
    assert w["none"].isHidden() and list(w["src"]) == ["p1"]


def test_more_parameters_than_one(qapp):
    h = page()
    w = h._coyote_ch[(0, "A")]
    for _ in range(3):
        w["add"].click()
    assert list(w["src"]) == ["p1", "p2", "p3"]
    w["src"]["p2"]["remove"].click()
    assert h.controller.calls[-1] == ("coyote_remove_source", 0, "A", "p2")
    assert list(w["src"]) == ["p1", "p3"]
    assert w["src_lay"].count() == 2
    while len(w["src"]) < limits.MAX_SOURCES:
        w["add"].click()
    assert not w["add"].isEnabled()                          # the most there can be


def test_float_or_bool_changes_what_can_be_set(qapp):
    """Blise's ask, 2026-12-21: the switch at the top of a parameter, and
    under it only what that kind has."""
    h = page_with(_src("p1"))
    s = h._coyote_ch[(0, "A")]["src"]["p1"]
    card = s["card"]
    assert s["kind"].button(0).isChecked()
    assert not s["float_box"].isHidden() and s["bool_box"].isHidden()
    s["kind"].button(1).click()
    assert h.controller.calls[-1][:5] == ("set_coyote_source", 0, "A", "p1", {"kind": "bool"})
    s = h._coyote_ch[(0, "A")]["src"]["p1"]
    assert s["card"] is card                     # the card stays: nothing jumps
    assert s["float_box"].isHidden() and not s["bool_box"].isHidden()
    assert s["kind"].button(1).isChecked()
    # While on: Intensity; Pulse: its length too
    assert not s["level"].isHidden() and s["burst_s"].isHidden()
    s["mode"].button(1).click()
    assert h.controller.calls[-1][4] == {"mode": "burst"}
    assert not s["burst_s"].isHidden()
    s["kind"].button(0).click()
    assert not s["float_box"].isHidden() and s["bool_box"].isHidden()


def test_a_parameters_settings_are_grey_while_its_channel_is_off(qapp):
    h = page_with(_src("p1"))
    h.controller.status["slots"][0]["channels"]["A"]["enabled"] = False
    h.refresh_coyote_status()
    s = h._coyote_ch[(0, "A")]["src"]["p1"]
    assert not s["threshold"].isEnabled() and not s["level"].isEnabled()


def test_the_live_line(qapp):
    h = page()
    h.controller.status["slots"][0]["channels"]["A"]["strength"] = 20
    h.refresh_coyote_status()
    h._refresh_coyote_live()
    assert "37 %" in h._coyote_ch[(0, "A")]["live"].text()
    assert h._coyote_ch[(1, "A")]["live"].text() == "Not connected"


def test_the_steps_point_at_its_controls(qapp):
    """Help mode finds each step's control by its explanation's title, so
    every step's target is on the page (the gallery generator stops on a
    missing one)."""
    from ui.help_mode import find_control
    h = page()
    h.window.resize(900, 2400)
    h.window.show()
    try:
        steps = page_steps.for_page("Coyote")
        assert steps
        for s in steps:
            for t in ((s.target,) if isinstance(s.target, str) else s.target):
                assert find_control([h.window], t) is not None, t
    finally:
        h.window.hide()


# --- in the app ----------------------------------------------------------------

def test_in_the_sidebar_with_its_own_icon():
    import inspect
    import ui_components
    from ui.views.dashboard import DashboardMixin
    src = inspect.getsource(ui_components.OscGoesPurrrUI)
    assert '"Coyote": self._build_coyote_view' in src
    assert ui_components.OscGoesPurrrUI._NAV_ICONS["Coyote"] == "coyote"
    assert "Coyote" in ui_components.OscGoesPurrrUI._NAV_TIPS
    assert DashboardMixin._FEATURE_VIEW_REQUIREMENTS["Coyote"] == ("feature_coyote",)


def test_it_says_beta_in_the_sidebar_settings_and_help():
    """A beta to test carefully wherever it is named (Blise's ask,
    2026-12-21)."""
    import inspect
    import ui_components
    from ui.views.settings import SettingsMixin
    ui = ui_components.OscGoesPurrrUI
    assert ui._NAV_BETA == ("Coyote",)
    assert ui._NAV_TIPS["Coyote"].startswith("Beta - test carefully")
    assert "feature_coyote" in SettingsMixin._BETA_FEATURES
    assert "test carefully" in SettingsMixin._FEATURE_TIPS["feature_coyote"]
    assert 'section("DG-Lab Coyote (beta)"' in inspect.getsource(SettingsMixin)
    assert page_steps.for_page("Coyote")[1].target == "Stop / Resume"


def test_the_coyote_is_an_identity_in_the_shockers_yellow(qapp):
    from ui import icons, theme
    assert "coyote" in icons.ICON_NAMES
    assert icons.IDENTITY_NAMES["coyote"] == "Coyote"
    assert icons.identity_color("coyote") == theme.hue(theme.COYOTE_HUE)
    assert theme.COYOTE_HUE == theme.SHOCKERS_HUE
    assert not icons.identity_icon("coyote", 16).isNull()


def test_the_question_and_settings_show_its_icon():
    from ui.views import interests
    assert interests.FEATURE_ICONS["feature_coyote"] == "coyote"
