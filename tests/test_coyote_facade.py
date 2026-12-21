"""The Coyotes in the app: the feature switch (off by default), the settings
store (two slots, every value inside coyote_limits, the full edition's keys
left alone), the controller facade (a Coyote is only ever one the user
picked for a slot, Feel it held back while Off, Home's On / Off kept),
their "It's connected" avatar parameters and their Home row.

Never a real radio: the engine runs on test_coyote_engine's fake one."""

import json
import queue
import time

import pytest

import coyote_limits as limits
import coyote_protocol as proto
import main
import settings_history
from controllers import presence_facade as tp
from controllers.coyote_facade import FEATURE_COYOTE, CoyoteFacade
from coyote_engine import CoyoteEngine
from settings.coyote import CoyoteSettingsManager, clean_slots
from test_coyote_engine import ADDR1, ADDR2, FakeRadio, is_zeroing
from ui.views.home_devices import coyote_row


class Host(CoyoteFacade):
    def __init__(self, features=(FEATURE_COYOTE,), scale=1.0, addresses=(ADDR1,)):
        self.features = set(features)
        self.scale = scale
        self.thread_queue = queue.Queue()
        self.logs = []
        self.radio = FakeRadio(addresses)

    def _coyote_new_engine(self, **kw):
        return CoyoteEngine(radio_factory=lambda: self.radio, beat=False, **kw)

    def get_feature_enabled(self, key):
        return key in self.features

    def get_master_scale(self):
        return self.scale

    def log_message(self, msg):
        self.logs.append(msg)

    def look(self):
        """Connect, and wait for the scan to end."""
        scans = self.radio.scans
        self.coyote_connect_now()
        assert _wait_for(lambda: self.radio.scans > scans
                         and not self.get_coyote_status()["scanning"])

    def pick(self, address=ADDR1, slot=0):
        """What the page does: look, put a found Coyote in a slot, and wait
        until it has said its strength is 0 (Strength and Feel it are grey
        until then)."""
        self.look()
        assert self.coyote_use(address, slot) is True

        def ready():
            s = self.get_coyote_status()["slots"][slot]
            return s["connected"] and all(
                c["strength"] == 0 and not c["zeroing"] for c in s["channels"].values())
        assert _wait_for(ready)
        return self.radio.links[address]


def _wait_for(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def host():
    h = Host()
    h._coyote_init()
    yield h
    h._coyote_shutdown()


# --- the feature switch ----------------------------------------------------

class TestFeatureSwitch:
    def test_off_by_default_and_offered(self):
        assert "feature_coyote" in main.OscGoesPurrrApp.FEATURE_KEYS
        assert "feature_coyote" in main.OscGoesPurrrApp._FEATURE_DEFAULT_OFF
        assert "feature_coyote" not in main.OscGoesPurrrApp.FEATURES_NOT_YET
        # Bluetooth, so not a Windows-only feature
        assert "feature_coyote" not in main.OscGoesPurrrApp.FEATURES_WINDOWS_ONLY

    def test_nothing_touches_the_radio_while_it_is_off(self):
        h = Host(features=())
        h._coyote_init()
        try:
            time.sleep(0.05)
            assert h.radio.scans == 0
            assert h.coyote_engine.status_snapshot()["wanted"] is False
        finally:
            h._coyote_shutdown()

    def test_on_does_not_connect_by_itself(self, host):
        time.sleep(0.05)
        assert host.radio.scans == 0           # auto-connect is off by default
        assert host.get_coyote_status()["connected"] is False

    def test_switching_the_feature_off_lets_go(self, host):
        link = host.pick()
        host._coyote_feature_changed(False)
        assert link.closed
        assert is_zeroing(link.b0()[-1])       # strength to 0 on the way out
        host._coyote_feature_changed(True)     # and it starts again


# --- the settings store ----------------------------------------------------

class TestSettings:
    def test_defaults(self):
        s = CoyoteSettingsManager()
        assert s.get_auto_connect() is False   # e-stim: only when asked
        assert s.get_enabled() is True
        slots = s.get_slots()
        assert len(slots) == limits.SLOTS == 2
        ch = slots[1]["channels"]["B"]
        # no limit of OGP's own: the device's full range (Blise's call, 2026-12-21)
        assert ch["limit"] == 200 and ch["enabled"] is False and ch["sources"] == []
        assert ch["hz"] == 100 and ch["rise_s"] == 1.0

    def test_every_value_stays_inside_the_table(self):
        s = CoyoteSettingsManager()
        s.set_channel(0, "A", {"limit": 99999, "hz": -4, "rise_s": 0,
                               "frequency_balance": 1e9, "enabled": "yes", "nonsense": 1})
        ch = s.get_channel(0, "A")
        assert ch["limit"] == 200 and ch["hz"] == 1 and ch["rise_s"] == 0.2
        assert ch["frequency_balance"] == 255
        assert ch["enabled"] is False          # only a real True switches it on
        assert "nonsense" not in ch
        assert s.get_channel(0, "B") == s.get_channel(1, "A")      # untouched

    def test_every_parameters_value_stays_inside_the_table(self):
        s = CoyoteSettingsManager()
        sid = s.add_source(0, "A", "/avatar/parameters/Contact/Thigh")
        s.set_source(0, "A", sid, {"gain": "x", "threshold": float("nan"), "level": 900,
                                   "burst_s": -1, "kind": "ratio", "mode": "forever",
                                   "id": "stolen", "nonsense": 1})
        src = s.get_channel(0, "A")["sources"][0]
        assert src["parameter"] == "Contact/Thigh"                 # bare
        assert src["gain"] == 1.0 and src["threshold"] == 0.0
        assert src["level"] == 100 and src["burst_s"] == 0.1
        assert src["kind"] == "float" and src["mode"] == "hold"
        assert src["id"] == sid and "nonsense" not in src

    def test_parameters_are_added_changed_and_removed(self):
        s = CoyoteSettingsManager()
        assert s.get_channel(0, "A")["enabled"] is False
        ids = [s.add_source(0, "A", f"P{i}") for i in range(limits.MAX_SOURCES)]
        assert len(set(ids)) == limits.MAX_SOURCES and all(ids)
        assert s.get_channel(0, "A")["enabled"] is True            # adding switches it on
        assert s.add_source(0, "A", "One/Too/Many") == ""          # the most there can be
        s.set_source(0, "A", ids[2], {"kind": "bool", "mode": "burst"})
        s.set_source(0, "A", ids[2], {"threshold": 0.4})
        s.set_source(0, "A", ids[2], {"kind": "float"})
        src = s.get_channel(0, "A")["sources"][2]
        # switching back finds a kind's values as they were
        assert src["kind"] == "float" and src["mode"] == "burst" and src["threshold"] == 0.4
        s.remove_source(0, "A", ids[0])
        left = s.get_channel(0, "A")["sources"]
        assert [x["id"] for x in left] == ids[1:]
        assert s.add_source(0, "A", "Back") not in ids[1:]         # a free id
        assert s.get_channel(0, "B")["sources"] == []              # untouched
        s.remove_source(0, "A", "nope")
        assert len(s.get_channel(0, "A")["sources"]) == limits.MAX_SOURCES

    def test_a_channel_from_before_keeps_its_contact_as_one_float(self):
        path = CoyoteSettingsManager.FILE_PATH
        path.write_text(json.dumps({"slots": [{"address": "", "channels": {"A": {
            "enabled": True, "parameter": "/avatar/parameters/Contact/Thigh",
            "threshold": 0.1, "gain": 2.0, "limit": 70}}}]}), encoding="utf-8")
        ch = CoyoteSettingsManager().get_channel(0, "A")
        assert ch["enabled"] is True and ch["limit"] == 70
        assert [(x["parameter"], x["kind"], x["threshold"], x["gain"]) for x in ch["sources"]] \
            == [("Contact/Thigh", "float", 0.1, 2.0)]
        assert "parameter" not in ch

    def test_ids_stay_unique_in_a_hand_edited_file(self):
        path = CoyoteSettingsManager.FILE_PATH
        path.write_text(json.dumps({"slots": [{"address": "", "channels": {"A": {
            "sources": [{"id": "p1"}, {"id": "p1"}, "junk", {"id": 4}] + [{}] * 20}}}]}),
            encoding="utf-8")
        sources = CoyoteSettingsManager().get_channel(0, "A")["sources"]
        assert len(sources) == limits.MAX_SOURCES
        assert len({x["id"] for x in sources}) == len(sources)

    def test_a_hand_edited_file_degrades_to_safe_values(self):
        path = CoyoteSettingsManager.FILE_PATH
        path.write_text(json.dumps({
            "auto_connect": "true", "slots": [{"address": 5, "channels": "x"}, "junk",
                                              {"address": "extra"}]}), encoding="utf-8")
        s = CoyoteSettingsManager()
        assert s.get_auto_connect() is False   # only a real true
        slots = s.get_slots()
        assert len(slots) == 2 and slots[0]["address"] == ""
        assert slots[0]["channels"]["A"]["limit"] == 200

    def test_the_full_editions_keys_are_left_alone(self):
        path = CoyoteSettingsManager.FILE_PATH
        old = {"address": "AA:BB", "limit_a": 77, "limit_b": 66,
               "channels": {"A": {"ogb_zone": "Pussy"}}}
        path.write_text(json.dumps(old), encoding="utf-8")
        s = CoyoteSettingsManager()
        s.set_channel(0, "A", {"limit": 50})
        saved = json.loads(path.read_text(encoding="utf-8"))
        for key, value in old.items():
            assert saved[key] == value
        assert saved["slots"][0]["channels"]["A"]["limit"] == 50
        # the full edition's device isn't taken over by guessing either
        assert saved["slots"][0]["address"] == ""

    def test_one_address_is_in_one_slot_only(self):
        s = CoyoteSettingsManager()
        s.set_address(0, ADDR1)
        s.set_address(1, ADDR1)
        assert [x["address"] for x in s.get_slots()] == ["", ADDR1]
        assert [x["address"] for x in clean_slots(
            [{"address": ADDR1}, {"address": ADDR1}])] == [ADDR1, ""]

    def test_swap_moves_the_addresses_not_the_settings(self):
        s = CoyoteSettingsManager()
        s.set_address(0, ADDR1)
        s.set_channel(0, "A", {"limit": 40})
        s.swap_slots()
        slots = s.get_slots()
        assert [x["address"] for x in slots] == ["", ADDR1]
        assert slots[0]["channels"]["A"]["limit"] == 40

    def test_undo_asks_before_anything_that_loosens(self):
        s = CoyoteSettingsManager()
        s.set_enabled(False)
        s.set_channel(1, "B", {"limit": 50})
        tight = json.loads(json.dumps(s.settings))
        s.set_enabled(True)
        s.set_channel(1, "B", {"limit": 150})
        s.set_antistuck(enabled=False)
        s.set_address(0, ADDR1)
        loose = json.loads(json.dumps(s.settings))
        asks = [a.text for a in CoyoteSettingsManager.history_asks(tight, loose)]
        assert any("on again" in t for t in asks)                  # un-Stop
        assert any("Coyote 2 channel B" in t and "150" in t for t in asks)
        assert any("anti-stuck" in t for t in asks)
        assert any(ADDR1 in t for t in asks)                       # a Coyote back in a slot
        # tightening never asks
        assert CoyoteSettingsManager.history_asks(loose, tight) == []

    def test_it_is_in_the_undo_history_under_its_own_name(self):
        assert CoyoteSettingsManager.HISTORY_KEY == "coyote"
        assert callable(settings_history.track)


# --- the facade --------------------------------------------------------------

class TestFacade:
    def test_connect_only_lists_a_coyote_nobody_picked(self, host):
        host.look()
        time.sleep(0.05)
        st = host.get_coyote_status()
        assert st["connected"] is False and host.radio.links == {}
        assert [d["address"] for d in st["found"]] == [ADDR1]
        assert host.coyote_settings.get_address(0) == ""

    def test_a_picked_coyote_is_remembered_and_connected(self, host):
        link = host.pick(ADDR1, 1)
        assert host.coyote_settings.get_address(1) == ADDR1
        st = host.get_coyote_status()
        assert st["slots"][1]["address"] == ADDR1 and st["slots"][1]["connected"]
        assert st["slots"][0]["connected"] is False
        assert st["found"] == []                 # it is somebody's now
        assert _wait_for(lambda: link.b0())
        assert link.writes[0][0] == 0xBF and is_zeroing(link.b0()[0])

    def test_found_coyotes_come_in_address_order_whatever_the_signal(self):
        h = Host(addresses=(ADDR2, ADDR1))        # ADDR2 has the stronger signal
        h._coyote_init()
        try:
            h.look()
            assert [d["address"] for d in h.get_coyote_status()["found"]] == [ADDR1, ADDR2]
        finally:
            h._coyote_shutdown()

    def test_only_an_address_the_scan_saw_can_be_picked(self, host):
        assert host.coyote_use(ADDR1, 0) is False          # nothing looked for yet
        host.look()
        assert host.coyote_use("12:34:56:78:9A:BC", 0) is False
        assert host.coyote_use("", 0) is False
        assert host.coyote_use(ADDR1, 9) is False
        assert host.coyote_use(None, 0) is False
        assert host.coyote_settings.get_slots()[0]["address"] == ""
        assert host.radio.links == {}

    def test_two_coyotes_two_slots(self):
        h = Host(addresses=(ADDR1, ADDR2))
        h._coyote_init()
        try:
            h.pick(ADDR2, 0)
            h.pick(ADDR1, 1)
            assert [s["address"] for s in h.coyote_settings.get_slots()] == [ADDR2, ADDR1]
            assert all(s["connected"] for s in h.get_coyote_status()["slots"])
        finally:
            h._coyote_shutdown()

    def test_a_remembered_coyote_comes_back_on_connect(self):
        h = Host()
        h._coyote_init()
        h.pick()
        h._coyote_shutdown()
        again = Host()
        again._coyote_init()
        try:
            assert again.get_coyote_status()["slots"][0]["address"] == ADDR1
            time.sleep(0.05)
            assert again.radio.scans == 0          # not by itself: auto-connect is off
            again.coyote_connect_now()
            assert _wait_for(lambda: again.get_coyote_status()["connected"])
        finally:
            again._coyote_shutdown()

    def test_status_carries_settings_and_the_devices_strength(self, host):
        host.set_coyote_channel(0, "A", {"limit": 60})
        host.coyote_add_source(0, "A", "P")
        link = host.pick()
        assert _wait_for(lambda: host.get_coyote_status()["slots"][0]["channels"]["A"]["strength"] == 0)
        ch = host.get_coyote_status()["slots"][0]["channels"]["A"]
        assert ch["limit"] == 60 and ch["enabled"] is True
        assert [x["parameter"] for x in ch["sources"]] == ["P"]
        # the limit reached the device before any output frame
        assert link.writes[0] == proto.encode_bf(60, 200, 160, 160, 0, 0)

    def test_a_changed_setting_keeps_the_connection_and_reaches_the_device(self, host):
        link = host.pick()
        host.set_coyote_channel(0, "B", {"limit": 30})
        host.coyote_engine.tick()
        assert _wait_for(lambda: proto.encode_bf(200, 30, 160, 160, 0, 0) in link.writes)
        assert not link.closed
        assert host.coyote_settings.get_address(0) == ADDR1

    def test_feel_it_is_held_back_while_output_is_off(self, host):
        host.pick()
        host.scale = 0.0
        assert host.coyote_feel(0, "A", True) is False
        assert any("Off" in m for m in host.logs)
        assert host.get_coyote_live()[0]["A"]["testing"] is False
        host.scale = 1.0
        assert host.coyote_feel(0, "A", True) is True
        assert host.get_coyote_live()[0]["A"]["testing"] is True
        assert host.coyote_feel(0, "A", False) is True      # switching off always goes

    def test_output_going_off_ends_feel_it(self, host):
        host.pick()
        assert host.coyote_feel(0, "A", True) is True
        host.scale = 0.0                           # the sidebar's Off, mid-pulse
        host.coyote_router.wake()
        assert _wait_for(lambda: host.get_coyote_live()[0]["A"]["testing"] is False)

    def test_feel_it_is_refused_until_the_coyote_has_said_zero(self):
        h = Host()
        h.radio.answer = False                    # it never answers
        h._coyote_init()
        try:
            h.look()
            assert h.coyote_use(ADDR1, 0) is True
            assert _wait_for(lambda: h.get_coyote_status()["slots"][0]["connected"])
            assert h.coyote_feel(0, "A", True) is False
            assert h.coyote_set_strength(0, "A", 20) is False
            assert h.get_coyote_live()[0]["A"]["testing"] is False
        finally:
            h._coyote_shutdown()

    def test_feel_it_needs_a_connection(self, host):
        assert host.coyote_feel(0, "A", True) is False
        assert any("not connected" in m for m in host.logs)

    def test_stop_is_kept_across_restarts(self, host):
        host.coyote_stop_all()
        assert host.get_coyote_status()["paused"] is True
        assert host.coyote_settings.get_enabled() is False
        again = Host()
        again._coyote_init()
        try:
            assert again.get_coyote_status()["paused"] is True
            again.coyote_resume()
            assert again.get_coyote_status()["paused"] is False
            assert again.coyote_settings.get_enabled() is True
        finally:
            again._coyote_shutdown()

    def test_stop_brings_a_raised_strength_back_to_zero(self, host):
        link = host.pick()
        assert _wait_for(lambda: host.get_coyote_status()["slots"][0]["channels"]["A"]["strength"] == 0)
        link.wheel(0, 25)
        assert _wait_for(lambda: host.get_coyote_status()["slots"][0]["channels"]["A"]["strength"] == 25)
        host.coyote_stop_all()
        assert _wait_for(lambda: link.strength == [0, 0])

    def test_forget_empties_the_slot_lets_go_and_lists_it_again(self, host):
        link = host.pick()
        host.coyote_forget(0)
        assert _wait_for(lambda: link.closed)
        assert host.coyote_settings.get_address(0) == ""
        st = host.get_coyote_status()
        assert st["slots"][0]["address"] == "" and not st["connected"]
        assert [d["address"] for d in st["found"]] == [ADDR1]      # to be picked again
        scans = host.radio.scans
        time.sleep(0.1)
        assert host.radio.scans == scans and len(host.radio.all_links) == 1

    def test_swap_reconnects_each_in_its_new_slot(self):
        h = Host(addresses=(ADDR1, ADDR2))
        h._coyote_init()
        try:
            h.pick(ADDR1, 0)
            h.pick(ADDR2, 1)
            h.coyote_swap_slots()
            assert [s["address"] for s in h.coyote_settings.get_slots()] == [ADDR2, ADDR1]
            assert _wait_for(lambda: len(h.radio.all_links) == 4
                             and all(s["connected"] for s in h.get_coyote_status()["slots"]))
        finally:
            h._coyote_shutdown()

    def test_let_go_stops_reconnecting(self, host):
        host.pick()
        host.coyote_disconnect()
        assert _wait_for(lambda: not host.get_coyote_status()["connected"])
        assert host.get_coyote_status()["wanted"] is False

    def test_the_strength_slider_asks_the_device(self, host):
        link = host.pick()
        assert _wait_for(lambda: host.get_coyote_status()["slots"][0]["channels"]["A"]["strength"] == 0)
        assert host.coyote_set_strength(0, "A", 4) is True
        host.coyote_engine.tick()
        assert _wait_for(lambda: link.strength[0] == 4)

    def test_an_osc_packet_for_a_parameter_wakes_the_router(self, host):
        host.coyote_add_source(1, "B", "Contact/Thigh")
        sid = host.coyote_add_source(1, "B", "")
        host.set_coyote_source(1, "B", sid, {"parameter": "Boop/Nose"})
        for name in ("Contact/Thigh", "Boop/Nose"):
            host.coyote_router._wake.clear()
            host._coyote_on_osc(f"/avatar/parameters/{name}")
            assert host.coyote_router._wake.is_set()

    def test_a_channel_setting_never_replaces_its_parameters(self, host):
        host.coyote_add_source(0, "A", "Contact/Thigh")
        host.set_coyote_channel(0, "A", {"sources": [], "limit": 30})
        ch = host.coyote_settings.get_channel(0, "A")
        assert ch["limit"] == 30 and len(ch["sources"]) == 1

    def test_a_parameter_found_on_the_avatar(self, host, monkeypatch):
        looks = []

        def names(found):
            def look():
                looks.append(1)
                return found
            return look
        sid = host.coyote_add_source(0, "A", "")
        monkeypatch.setattr(host, "_coyote_avatar_names", names({"Contact/Thigh"}))
        assert host.get_coyote_sources_found(0, "A") == {sid: None}     # no name yet
        assert looks == []                                             # nothing to look for
        assert host.get_coyote_sources_found(0, "B") == {}
        host.set_coyote_source(0, "A", sid, {"parameter": "Contact/Thigh"})
        other = host.coyote_add_source(0, "A", "Boop")
        blank = host.coyote_add_source(0, "A", "")
        assert host.get_coyote_sources_found(0, "A") == {sid: True, other: False, blank: None}
        assert looks == [1]                                            # one look for all
        monkeypatch.setattr(host, "_coyote_avatar_names", names(None))
        assert set(host.get_coyote_sources_found(0, "A").values()) == {None}

    def test_what_the_avatar_sends_says_float_or_bool(self, host, monkeypatch):
        from controllers import coyote_facade
        values = {"Boop": True, "Near": 0.4, "Count": 3}
        monkeypatch.setattr(coyote_facade.store, "get_values",
                            lambda names: {n: values[n] for n in names if n in values})
        kinds = {}
        for name in ("Boop", "Near", "Count", "Unknown"):
            sid = host.coyote_add_source(0, "B", name)
            kinds[name] = next(x["kind"] for x in host.coyote_settings.get_channel(0, "B")
                               ["sources"] if x["id"] == sid)
        assert kinds == {"Boop": "bool", "Near": "float", "Count": "float", "Unknown": "float"}
        # Pick… sets it too; a typed name (no guess) or an unknown one keeps it
        sid = host.coyote_add_source(0, "A", "")
        host.set_coyote_source(0, "A", sid, {"parameter": "Boop"}, guess_kind=True)
        assert host.coyote_settings.get_channel(0, "A")["sources"][0]["kind"] == "bool"
        host.set_coyote_source(0, "A", sid, {"parameter": "Near"})
        assert host.coyote_settings.get_channel(0, "A")["sources"][0]["kind"] == "bool"
        host.set_coyote_source(0, "A", sid, {"parameter": "Unknown"}, guess_kind=True)
        assert host.coyote_settings.get_channel(0, "A")["sources"][0]["kind"] == "bool"

    def test_a_removed_parameter_plays_no_more(self, host):
        sid = host.coyote_add_source(0, "A", "Contact/Thigh")
        host.coyote_remove_source(0, "A", sid)
        assert host.coyote_settings.get_channel(0, "A")["sources"] == []


# --- "It's connected" --------------------------------------------------------

class TestPresence:
    def test_default_names(self):
        assert tp._FIXED_DEFAULTS[tp.SLOT_COYOTE] == "OGP/CoyoteConnected"
        assert tp._FIXED_DEFAULTS[tp.coyote_slot(0)] == "OGP/Coyote1Connected"
        assert tp._FIXED_DEFAULTS[tp.coyote_slot(1)] == "OGP/Coyote2Connected"

    def test_one_for_any_and_one_per_slot(self):
        class P(tp.PresenceFacade):
            def __init__(self, here, feature=True):
                class E:
                    def connected_slots(self_inner):
                        return here
                self.coyote_engine = E()
                self.feature = feature

            def get_feature_enabled(self, key):
                return self.feature and key == FEATURE_COYOTE

        got = P({1})._presence_devices()
        assert got[tp.SLOT_COYOTE] is True
        assert got[tp.coyote_slot(0)] is False and got[tp.coyote_slot(1)] is True
        assert P(set())._presence_devices()[tp.SLOT_COYOTE] is False
        assert tp.SLOT_COYOTE not in P({0}, feature=False)._presence_devices()


# --- Home's row ---------------------------------------------------------------

class TestHomeRow:
    def _st(self, **kw):
        base = {"available": True, "paused": False, "scanning": False, "last_error": "",
                "slots": [{"slot": 0, "connected": False, "battery": None},
                          {"slot": 1, "connected": False, "battery": None}]}
        base.update(kw)
        return base

    def test_offline(self):
        row = coyote_row(self._st())
        assert row["connected"] is False and row["up"] is False
        assert row["pill"] == ("OFFLINE", "idle") and row["icon"] == "coyote"
        assert row["share"] is None and row["armed"] is None

    def test_says_which_are_connected_and_their_battery(self):
        st = self._st(slots=[{"slot": 0, "connected": True, "battery": 80},
                             {"slot": 1, "connected": True, "battery": None}])
        row = coyote_row(st)
        assert row["up"] is True and row["pill"] is None
        assert "Coyote 1 80 %" in row["summary"] and "Coyote 2" in row["summary"]

    def test_stopped_is_not_up(self):
        st = self._st(paused=True, slots=[{"slot": 0, "connected": True, "battery": 5}])
        row = coyote_row(st)
        assert row["connected"] is True and row["enabled"] is False and row["up"] is False

    def test_says_why_it_is_not_there(self):
        assert "Bluetooth" in coyote_row(self._st(available=False))["summary"]
        assert "Looking" in coyote_row(self._st(scanning=True))["summary"]
        assert coyote_row(self._st(last_error="No Coyote found"))["summary"] == "No Coyote found"
