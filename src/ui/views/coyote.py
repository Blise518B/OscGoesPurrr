"""Coyote view — up to two DG-Lab Coyote 3.0 e-stim units over Bluetooth,
each channel played by parameters on your avatar.

This edition's cards (Avatar Remote's design, like the PSVR2 page): every
value is a slider with the number written out, never a spin box. Mixin for
ui_components.OscGoesPurrrUI, shown while `feature_coyote` is on (Settings →
Features). Top to bottom:

  * the Beta bar, pinned above the page so it never scrolls away (Blise's
    ask, 2026-12-21: a beta friends test first): "test carefully", and the
    big Stop / Resume (Home's On / Off);
  * the Coyotes' frame, one slim card -- Link: Connect (look for Coyotes:
    the slots' own are connected, any other is listed to be picked for a
    slot -- never taken by itself), Let go, Swap 1 and 2 once both slots
    hold one;
  * a frame per slot (Coyote 1, Coyote 2), its state (connected and the
    battery, its address, Forget, Stop all) in the frame's header bar, then
    two cards, one over the other:
      - Right now   — per channel the strength the device is set to (the
                      wheel's; − and + ask the device for a step), what is
                      playing, and the test: a box of its own in the warning
                      colour whose button plays only while it is held;
      - Set up      — one channel at a time (A | B): the avatar parameters
                      that play it, a card each with Float | Bool at its top
                      and that kind's settings under it (Blise's ask,
                      2026-12-21), how it feels (pulses, fade in), its
                      limit, and -- folded -- the two balance values
                      the device keeps. Nothing in it plays anything
                      (Blise's ask, 2026-12-16: the test apart from the
                      settings).
    A slot without a Coyote shows only where one comes from.
  * Coyote settings, at the bottom -- what is set once (Blise's ask,
    2026-12-21: what you use every time comes first): Connect when OGP
    starts, the Coyotes' own anti-stuck, Tell VRChat.

How strong a channel plays is the device's own strength; the avatar only
moves how much of it plays (coyote_engine says why). Everything goes
through the controller's Coyote facade (Demeter rule); this file only
draws widgets and forwards primitive values.
"""

from typing import Any, Callable, Dict, Optional, Tuple

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QFrame, QLabel, QLineEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

import coyote_limits as limits
from coyote_protocol import HIDDEN_NAME_HINT
from constants import BTN_HEIGHT_SMALL
from coyote_limits import CHANNELS, SLOTS
from ui.frame_clock import when_on_screen
from ui.layout_helpers import hbox as _hbox, vbox as _vbox
from ui.osc_variable_picker import open_osc_variable_picker
from ui.theme import COYOTE_HUE
from ui.views.antistuck_box import AntiStuckBox
from ui.views.card_parts import segmented
from ui.views.param_cards import CARD_W
from ui.views.pishock_cards import (
    ValueSlider, card_rule, category_frame, mini_button, state_pill,
)
from ui.widgets import ToggleSwitch
from utilities import strip_param_prefix

VIEW_NAME = "Coyote"
# The Beta bar's words (Blise's ask, 2026-12-21: released as a beta for
# friends to test, "test carefully", with a big stop button at the top).
BETA_TITLE = "Beta - test carefully"
BETA_LINE = ("New in OGP and still being tested. Start at a low strength "
             "and keep Stop in reach: it stays here while you scroll.")
BETA_STOPPED = ("Stopped: every strength is at 0 until you press Resume. "
                "Then turn it up again, slowly.")


def link_text(st: Dict[str, Any]) -> Tuple[str, str, str]:
    """(pill text, tone, the line under it) from get_coyote_status(). Pure."""
    slots = st.get("slots") or []
    here = sum(1 for s in slots if s.get("connected"))
    if not st.get("available", True):
        return ("Bluetooth unavailable", "err",
                st.get("last_error") or "This PC has no Bluetooth OGP can use.")
    if here and st.get("paused"):
        return ("Stopped", "warn", "Stopped: every strength is at 0. Press Resume, "
                                   "then turn the strength up again.")
    if here:
        known = sum(1 for s in slots if s.get("address"))
        line = ""
        if st.get("scanning"):
            line = "Looking for the other Coyote…"
        elif known > here:
            line = st.get("last_error") or "One Coyote isn't in reach or is switched off."
        elif st.get("output_off"):
            line = "Output is Off: nothing plays until it is switched on."
        return (f"{here} connected", "ok", line)
    if st.get("scanning"):
        return ("Looking…", "run", "Looking for Coyotes nearby. It takes a few seconds.")
    found = len(st.get("found") or [])
    if found and not any(s.get("address") for s in slots):
        return ("Pick your Coyote", "run",
                f"Found {found} nearby. Pick yours below: OGP never takes one by itself.")
    if st.get("wanted"):
        return ("Waiting for a Coyote", "run",
                st.get("last_error") or "Switch your Coyote on. The DG-Lab app has to "
                                        "be closed, or disconnected from it. "
                                        + HIDDEN_NAME_HINT)
    return ("Not connected", "off",
            st.get("last_error") or "Switch your Coyote on, then press Connect.")


def slot_text(slot: Dict[str, Any]) -> Tuple[str, str, str]:
    """(pill text, tone, line) for one slot of get_coyote_status(). Pure."""
    if slot.get("connected"):
        battery = slot.get("battery")
        pill = "Connected" if battery is None else f"Connected · {int(battery)} %"
        line = "" if slot.get("feedback") else (
            "It hasn't answered yet - nothing plays until it says its strength is 0.")
        return (pill, "ok", line)
    if slot.get("address"):
        return ("Not found", "warn", "Remembered here, but switched off or out of reach.")
    return ("Empty", "idle", "Switch a Coyote on, press Connect, then pick it "
                             "from the ones found. Not listed? " + HIDDEN_NAME_HINT)


def signal_text(rssi) -> str:
    """How near a found Coyote is, in words (its Bluetooth signal). Pure."""
    try:
        rssi = int(rssi)
    except (TypeError, ValueError):
        return ""
    if rssi >= -55:
        return "right here"
    if rssi >= -72:
        return "near"
    return "far away"


def found_text(device: Dict[str, Any]) -> str:
    """One found Coyote's line. Pure."""
    parts = [str(device.get("address") or "")]
    near = signal_text(device.get("rssi"))
    if near:
        parts.append(f"{near} ({int(device['rssi'])} dBm)")
    return " · ".join(p for p in parts if p)


def live_text(ch: Dict[str, Any], live: Dict[str, Any], connected: bool) -> str:
    """A channel's Right now line. Pure."""
    if not connected:
        return "Not connected"
    if ch.get("zeroing"):
        return "Setting the strength to 0…"
    strength = ch.get("strength")
    out = float(live.get("out") or 0.0)
    if live.get("testing"):
        head = "Feel it"
    else:
        head = f"Avatar {100 * float(live.get('strength') or 0.0):.0f} %"
    if not strength:
        return f"{head}  ·  strength is 0, so nothing is felt"
    return f"{head}  ·  {out:.0f} % of {int(strength)}"


def _hz(v: float) -> str:
    return f"{v:.0f} a second"


class StrengthStepper(QWidget):
    """The channel's strength -- the Coyote's own, the wheel's -- as a big
    number between − and +. Each press asks the device for one step more or
    less (held, it repeats); the number shows what the device says, or what
    was asked while it climbs. Never past `hi`, the channel's limit."""

    def __init__(self, on_change: Callable[[int], None]):
        super().__init__()
        self._on_change = on_change
        self._value = 0
        self._hi = limits.default("limit")
        lay = _hbox(0, 6)
        self.setLayout(lay)
        self.minus = QPushButton("−")
        self.plus = QPushButton("+")
        for b, step in ((self.minus, -1), (self.plus, 1)):
            b.setObjectName("coyoteStep")
            b.setFixedSize(32, 32)
            b.setCursor(Qt.PointingHandCursor)
            b.setAutoRepeat(True)
            b.setAutoRepeatDelay(400)
            b.setAutoRepeatInterval(90)
            b.clicked.connect(lambda _=False, s=step: self.step(s))
        self.number = QLabel("0")
        self.number.setObjectName("coyoteStrength")
        self.number.setAlignment(Qt.AlignCenter)
        self.number.setMinimumWidth(44)
        self.of = QLabel("")
        self.of.setProperty("muted", "true")
        lay.addWidget(self.minus)
        lay.addWidget(self.number)
        lay.addWidget(self.plus)
        lay.addWidget(self.of)
        lay.addStretch(1)
        self._show()

    def value(self) -> int:
        return self._value

    def set_value(self, v) -> None:
        """From the device: shown, not sent back."""
        try:
            self._value = max(0, min(self._hi, int(round(float(v)))))
        except (TypeError, ValueError):
            self._value = 0
        self._show()

    def set_range(self, _lo, hi) -> None:
        self._hi = max(0, int(hi))
        if self._value > self._hi:
            self._value = self._hi
        self._show()

    def step(self, d: int) -> None:
        v = max(0, min(self._hi, self._value + int(d)))
        if v != self._value:
            self._value = v
            self._show()
            self._on_change(v)

    def _show(self) -> None:
        self.number.setText(str(self._value))
        self.of.setText(f"of {self._hi}")


class CoyoteMixin:

    _is_updating_coyote = False

    def _build_coyote_view(self, parent_layout: QVBoxLayout):
        # The Beta bar and its big Stop first; the window pins it above the
        # page (ui_components._wrap_page), so it never scrolls away.
        beta = self._build_coyote_beta_bar()
        parent_layout.addWidget(beta)
        if not isinstance(getattr(self, "_pinned_tops", None), dict):
            self._pinned_tops = {}
        self._pinned_tops[VIEW_NAME] = beta

        title = QLabel(VIEW_NAME)
        title.setObjectName("viewTitle")
        title.setAlignment(Qt.AlignHCenter)
        parent_layout.addWidget(title)
        parent_layout.addWidget(self._muted_label(
            "DG-Lab Coyote 3.0 e-stim, one or two, over Bluetooth. The wheel sets "
            "how strong; a touch on your avatar only plays it. Never place the "
            "pads so the current crosses your chest."))

        self._coyote_ch: Dict[Tuple[int, str], Dict[str, Any]] = {}
        self._coyote_slot: Dict[int, Dict[str, Any]] = {}

        # What you use every time first: the link, then the Coyotes. What is
        # set once goes to the bottom.
        frame, root, flow, _head = category_frame("DG-Lab Coyote", COYOTE_HUE, icon="coyote")
        flow.parentWidget().hide()      # one full-width card, no columns
        root.addWidget(self._build_coyote_link_card())
        parent_layout.addWidget(frame)

        for i in range(SLOTS):
            sframe, sroot, sflow, shead = category_frame(
                f"Coyote {i + 1}", COYOTE_HUE, icon="coyote")
            self._build_coyote_slot_head(i, sroot, shead)
            live = self._build_coyote_live_card(i)
            setup = self._build_coyote_setup_card(i)
            self._coyote_slot[i]["cards"] += [live, setup]
            # one over the other, each the frame's full width
            sflow.parentWidget().hide()
            sroot.addWidget(live)
            sroot.addWidget(setup)
            parent_layout.addWidget(sframe)

        bframe, _broot, bflow, _bhead = category_frame(
            "Coyote settings", COYOTE_HUE, icon="coyote")
        bflow.addWidget(self._build_coyote_connection_card())
        bflow.addWidget(self._build_coyote_safety_card())
        tell = self._build_coyote_presence_card()
        if tell is not None:
            bflow.addWidget(tell)
        parent_layout.addWidget(bframe)
        parent_layout.addStretch(1)

        self._coyote_status_timer = QTimer()
        self._coyote_status_timer.setInterval(1000)
        self._coyote_status_timer.timeout.connect(when_on_screen(self, self._coyote_tick_status))
        self._coyote_status_timer.start()
        self._coyote_live_timer = QTimer()
        self._coyote_live_timer.setInterval(150)
        self._coyote_live_timer.timeout.connect(when_on_screen(self, self._refresh_coyote_live))
        self._coyote_live_timer.start()
        self.refresh_coyote_status()

    # ---- cards ---------------------------------------------------------

    @staticmethod
    def _coyote_card(title: str, min_w: int = CARD_W):
        """Avatar Remote's card in the Coyotes' frame: a title, then rows."""
        card = QFrame()
        card.setObjectName("paramCard")
        card.setProperty("hue", COYOTE_HUE)
        card.setMinimumWidth(min_w)
        lay = _vbox(0, 8)
        lay.setContentsMargins(12, 10, 10, 12)
        card.setLayout(lay)
        head = QLabel(title)
        head.setObjectName("paramLabel")
        lay.addWidget(head)
        return card, lay

    @staticmethod
    def _coyote_wrap(text: str = "") -> QLabel:
        lbl = QLabel(text)
        lbl.setProperty("muted", "true")
        lbl.setWordWrap(True)
        return lbl

    def _build_coyote_beta_bar(self) -> QWidget:
        """Beta: test carefully, and the big Stop (Blise's ask, 2026-12-21:
        friends test it first). Pinned above the page, so Stop is one click
        away wherever the page is scrolled to."""
        outer = QWidget()
        outer.setObjectName("coyoteBetaPin")
        outer_lay = _vbox(0, 0)
        outer_lay.setContentsMargins(20, 12, 20, 6)
        outer.setLayout(outer_lay)
        bar = QFrame()
        bar.setObjectName("coyoteBeta")
        outer_lay.addWidget(bar)
        row = _hbox(0, 12)
        row.setContentsMargins(12, 8, 8, 8)
        bar.setLayout(row)
        pill = state_pill("BETA", "warn")
        row.addWidget(pill, 0, Qt.AlignVCenter)
        words = _vbox(0, 2)
        head = QLabel(BETA_TITLE)
        head.setObjectName("coyoteBetaTitle")
        words.addWidget(head)
        self._coyote_beta_line = QLabel(BETA_LINE)
        self._coyote_beta_line.setObjectName("coyoteBetaLine")
        self._coyote_beta_line.setWordWrap(True)
        words.addWidget(self._coyote_beta_line)
        row.addLayout(words, 1)
        self._coyote_stop_btn = QPushButton("Stop")
        self._coyote_stop_btn.setObjectName("coyoteBigStop")
        self._coyote_stop_btn.setProperty("paused", "false")
        self._coyote_stop_btn.setCursor(Qt.PointingHandCursor)
        self._coyote_stop_btn.clicked.connect(self._on_coyote_stop)
        row.addWidget(self._coyote_stop_btn, 0, Qt.AlignVCenter)
        tip = ("The Coyote is new in OGP and only a few people have tested it "
               "yet. Start at a low strength and keep this button in reach. "
               "It stays at the top of the page while you scroll.<br><br>"
               "<b>Stop</b> stops every channel of every Coyote now and sets its "
               "strength back to 0, and keeps it there until you press "
               "<b>Resume</b> - even after a restart. The same as the Coyote "
               "switch on Home. After Resume the strength is still 0: turn it "
               "up again.")
        self._explain(self._coyote_stop_btn, "Stop / Resume", tip)
        self._explain(pill, "Beta: test carefully", tip)
        return outer

    def _build_coyote_link_card(self):
        card, lay = self._coyote_card("Link", 2 * CARD_W + 10)
        row = _hbox(0, 8)
        self._coyote_pill = state_pill("Not connected", "off")
        row.addWidget(self._coyote_pill)
        self._explain(self._coyote_pill, "Link",
                      "Whether OGP is connected to your Coyotes over Bluetooth. A "
                      "Coyote takes one connection: while the DG-Lab app holds it, "
                      "OGP can't find it.")
        row.addStretch(1)
        self._coyote_swap_btn = mini_button("Swap 1 and 2")
        self._coyote_swap_btn.clicked.connect(self._on_coyote_swap)
        row.addWidget(self._coyote_swap_btn)
        self._explain(self._coyote_swap_btn, "Swap 1 and 2",
                      "The two Coyotes trade slots - and with the slot its "
                      "channels' settings and contacts. Both reconnect, starting "
                      "at strength 0. Shown once both slots hold a Coyote.")
        self._coyote_connect_btn = mini_button("Connect", role="primary")
        self._coyote_connect_btn.clicked.connect(self._on_coyote_connect)
        row.addWidget(self._coyote_connect_btn)
        self._explain(self._coyote_connect_btn, "Connect",
                      "Looks for Coyotes nearby and connects the ones in your "
                      "slots. Any other it finds is listed under it for you to "
                      "pick - OGP never takes a Coyote by itself, so it can't end "
                      "up driving somebody else's. Every connection starts with "
                      "the strength at 0, and Strength and the test stay grey "
                      "until the Coyote has said so.")
        self._coyote_release_btn = mini_button("Let go")
        self._coyote_release_btn.clicked.connect(self._on_coyote_release)
        row.addWidget(self._coyote_release_btn)
        self._explain(self._coyote_release_btn, "Let go",
                      "Sets every strength to 0 and disconnects, so the DG-Lab app "
                      "can have the Coyotes. OGP stays away until you press Connect.")
        lay.addLayout(row)
        self._coyote_info = self._coyote_wrap()
        lay.addWidget(self._coyote_info)
        # the Coyotes the last look found that no slot holds: one row each
        self._coyote_found = QWidget()
        self._coyote_found_lay = _vbox(0, 6)
        self._coyote_found.setLayout(self._coyote_found_lay)
        self._coyote_found_key = None
        self._coyote_use_btns = {}
        self._coyote_found_labels = {}
        self._coyote_found.hide()
        lay.addWidget(self._coyote_found)
        return card

    def _build_coyote_connection_card(self):
        card, lay = self._coyote_card("Connection")
        self._coyote_auto = ToggleSwitch("Connect when OGP starts")
        self._coyote_auto.toggled.connect(
            lambda on: None if self._is_updating_coyote
            else self.controller.set_coyote_auto_connect(bool(on)))
        lay.addWidget(self._coyote_auto)
        self._explain(self._coyote_auto, "Connect when OGP starts",
                      "On: OGP looks for the Coyotes it remembers whenever it "
                      "starts, and keeps them connected. Off (the default): only "
                      "after you press Connect. Either way a connection starts "
                      "with the strength at 0.")
        lay.addWidget(self._coyote_wrap(
            "Only the Coyotes in your slots: a new one is always picked by hand."))
        lay.addStretch(1)
        return card

    def _build_coyote_safety_card(self):
        card, lay = self._coyote_card("Safety")
        lay.addWidget(self._coyote_wrap(
            "Off, the sidebar's strength and VRChat going silent hold every "
            "channel back, and if OGP stops sending, the Coyotes go quiet "
            "within half a second."))
        self._coyote_antistuck = AntiStuckBox(
            "Coyote anti-stuck", "a channel playing", get=None,
            set_=lambda **ch: self.controller.set_coyote_antistuck(**ch),
            explain=self._explain, hue=COYOTE_HUE, stacked=True)
        lay.addWidget(self._coyote_antistuck)
        return card

    def _build_coyote_presence_card(self):
        getter = getattr(self.controller, "get_device_connected_param", None)
        if not callable(getter):
            return None
        card, lay = self._coyote_card("Tell VRChat", 2 * CARD_W + 10)
        lay.addWidget(self._coyote_wrap(
            "Bools on your avatar that are true while a Coyote is connected."))
        tip = ("Sends a Bool avatar parameter that is <b>true while OGP is "
               "connected to a Coyote</b> and false while it isn't - one for any "
               "Coyote, and one for each slot - so your avatar can show that it "
               "is live.<br><br>They are on by default under these names, so an "
               "avatar asset made for OGP can use them. Add a Bool with the name "
               "to your avatar's parameters; the name is yours to change, or "
               "<b>Pick…</b> one your avatar already sends. Each is sent again "
               "whenever you change avatar, and goes false when you close the app.")
        rows = [("coyote", "Any Coyote")] + [(f"coyote:{i}", f"Coyote {i + 1}")
                                              for i in range(SLOTS)]
        for slot, label in rows:
            enabled, name = getter(slot)
            lay.addWidget(self._build_connected_param_row(
                label, enabled, name,
                lambda on, n, s=slot: self.controller.set_device_connected_param(s, on, n),
                "Tell VRChat while a Coyote is connected", tip, label_width=118))
        self._explain(card, "Tell VRChat while a Coyote is connected", tip)
        return card

    def _build_coyote_slot_head(self, slot: int, root, head) -> None:
        """A slot's own state, in its frame's header bar: connected or not,
        which Coyote, Forget -- and a line under the bar for the rest."""
        pill = state_pill("Empty", "idle")
        head.addWidget(pill)
        self._explain(pill, f"Coyote {slot + 1}",
                      "Whether this slot's Coyote is connected. A slot remembers "
                      "its Coyote, so it comes back to the same place - and the "
                      "same contacts - every time. Not sure which one this is? "
                      "Turn a wheel and watch which Strength moves.")
        address = QLabel("")
        address.setProperty("muted", "true")
        head.addWidget(address)
        forget = mini_button("Forget")
        forget.clicked.connect(lambda _=False, i=slot: self._on_coyote_forget(i))
        head.addWidget(forget)
        self._explain(forget, "Forget",
                      "Empties this slot: its Coyote is let go (strength to 0 "
                      "first) and no longer looked for. The channels' settings "
                      "stay. Connect lists it again, to be picked.")
        stop = mini_button("Stop all", role="danger")
        stop.clicked.connect(lambda _=False: self._on_coyote_stop())
        head.addWidget(stop)
        self._explain(stop, "Stop all",
                      "The same as Stop at the top, here where the strength and "
                      "the test are: every channel of every Coyote stops now and "
                      "its strength goes back to 0, until you press Resume.")
        info = self._coyote_wrap()
        info.setContentsMargins(8, 0, 8, 0)
        root.insertWidget(1, info)          # right under the header bar
        self._coyote_slot[slot] = {"pill": pill, "address": address, "forget": forget,
                                   "stop": stop, "info": info, "cards": []}

    def _build_coyote_live_card(self, slot: int):
        """Right now: per channel the strength (the wheel's), what is
        playing, and the test -- a box of its own in the warning colour,
        playing only while its button is held."""
        card, lay = self._coyote_card("Right now", 2 * CARD_W + 10)
        cols = _hbox(0, 16)
        lay.addLayout(cols)
        for channel in CHANNELS:
            col = _vbox(0, 6)
            cols.addLayout(col, 1)
            w = self._coyote_ch.setdefault((slot, channel), {})
            head = _hbox(0, 6)
            name = QLabel(f"Channel {channel}")
            name.setObjectName("paramLabel")
            head.addWidget(name)
            head.addStretch(1)
            col.addLayout(head)

            w["strength"] = StrengthStepper(
                lambda v, c=channel: self.controller.coyote_set_strength(slot, c, int(v)))
            col.addWidget(self._coyote_wrap("Strength (the wheel)"))
            col.addWidget(w["strength"])
            self._explain(w["strength"], "Strength",
                          "How strong this channel is - the Coyote's own setting, the "
                          "one its wheel turns. − and + ask the device for one step "
                          "less or more (hold to repeat); the number follows the "
                          "wheel too, and the wheel always wins. It can't pass the "
                          "limit in Set up. A touch never changes it: touches only "
                          "decide how much of it plays. Every connection starts at 0.")

            col.addWidget(self._coyote_wrap("Playing now"))
            w["meter"] = QProgressBar()
            w["meter"].setRange(0, 100)
            w["meter"].setTextVisible(False)
            w["meter"].setProperty("tone", "live")
            col.addWidget(w["meter"])
            self._explain(w["meter"], "Playing now",
                          "How much of the strength is playing right now, 0 to 100 %. "
                          "Off, the sidebar's strength and anti-stuck hold it back.")
            w["live"] = self._coyote_wrap("")
            col.addWidget(w["live"])
            self._explain(w["live"], "Right now",
                          "What is playing on this channel, live: quiet, the test, "
                          "or how much of the strength your avatar plays.")

            test = QFrame()
            test.setObjectName("coyoteTest")
            tl = _vbox(0, 6)
            tl.setContentsMargins(10, 8, 10, 10)
            test.setLayout(tl)
            th = _hbox(0, 6)
            tt = QLabel("Test")
            tt.setObjectName("coyoteTestTitle")
            th.addWidget(tt)
            th.addStretch(1)
            hint = QLabel("plays while held")
            hint.setObjectName("coyoteTestHint")
            th.addWidget(hint)
            tl.addLayout(th)
            w["feel"] = QPushButton("Hold to feel")
            w["feel"].setObjectName("coyoteHold")
            w["feel"].setCursor(Qt.PointingHandCursor)
            # pressed / released, never clicked: it plays exactly as long as
            # the button is held (Qt releases it when the pointer slides off)
            w["feel"].pressed.connect(lambda c=channel: self._on_coyote_hold(slot, c, True))
            w["feel"].released.connect(lambda c=channel: self._on_coyote_hold(slot, c, False))
            tl.addWidget(w["feel"])
            col.addWidget(test)
            self._explain(w["feel"], "Hold to feel",
                          "Plays this channel in full, at the strength it is set to, "
                          "for as long as you hold the button (ten seconds at most). "
                          "The way to set the strength: start at 0, hold it, and "
                          "turn the wheel up slowly until it is as strong as you "
                          "ever want a touch to be. Nothing from your avatar is "
                          "needed for it.")
            col.addStretch(1)
        return card

    def _build_coyote_setup_card(self, slot: int):
        """Set up: what plays each channel, how it feels, its limit and what
        the Coyote keeps -- one channel at a time, picked at the top.
        Nothing here plays anything."""
        card, lay = self._coyote_card("Set up", 2 * CARD_W + 10)
        top = _hbox(0, 8)
        hint = self._coyote_wrap("")
        top.addWidget(hint, 1)
        bodies: Dict[str, QWidget] = {}

        def pick(index: int) -> None:
            channel = CHANNELS[index]
            self._coyote_slot[slot]["shown"] = channel
            for c, body in bodies.items():
                body.setVisible(c == channel)
            hint.setText(f"Nothing here plays anything. It decides what your avatar "
                         f"does to channel {channel}.")

        seg, group = segmented([f"Channel {c}" for c in CHANNELS], COYOTE_HUE, pick)
        top.addWidget(seg, 0, Qt.AlignTop)
        lay.addLayout(top)
        self._coyote_slot[slot]["seg"] = group
        for channel in CHANNELS:
            bodies[channel] = self._build_coyote_setup_body(slot, channel)
            lay.addWidget(bodies[channel])
        self._coyote_slot[slot]["bodies"] = bodies
        pick(0)
        return card

    def _coyote_section(self, lay, title: str) -> QLabel:
        lay.addSpacing(2)
        lay.addWidget(card_rule())
        head = QLabel(title)
        head.setObjectName("coyoteSection")
        lay.addWidget(head)
        return head

    def _build_coyote_setup_body(self, slot: int, channel: str) -> QWidget:
        """Two columns: what plays the channel on the left; how it feels, its
        limit and what the device keeps on the right."""
        body = QWidget()
        cols = _hbox(0, 16)
        body.setLayout(cols)
        left, right = _vbox(0, 8), _vbox(0, 8)
        cols.addLayout(left, 1)
        cols.addLayout(right, 1)
        lay = left
        w = self._coyote_ch.setdefault((slot, channel), {})
        w["body"] = body
        set_ch = self.controller.set_coyote_channel

        def change(key, cast=float):
            return lambda v: set_ch(slot, channel, {key: cast(v)})

        # -- what plays it: a card per parameter ---------------------------
        self._coyote_section(lay, "Plays from your avatar")
        row = _hbox(0, 8)
        w["on"] = ToggleSwitch("On")
        w["on"].toggled.connect(
            lambda on: None if self._is_updating_coyote
            else set_ch(slot, channel, {"enabled": bool(on)}))
        row.addWidget(w["on"])
        row.addStretch(1)
        w["add"] = mini_button("+ Add parameter")
        w["add"].clicked.connect(lambda _=False: self._on_coyote_add_source(slot, channel))
        row.addWidget(w["add"])
        lay.addLayout(row)
        self._explain(w["on"], "On",
                      "Whether the parameters below play this channel. Off: only "
                      "the test does.")
        self._explain(w["add"], "Add parameter",
                      "Adds a parameter from your avatar that plays this channel "
                      f"- up to {limits.MAX_SOURCES}; the strongest of them plays. "
                      "A Float is a value from 0 to full: a contact's closeness, a "
                      "PhysBone's stretch, a radial. A Bool is on or off: a contact "
                      "that is touched or not, a toggle.")
        w["none"] = self._coyote_wrap(
            "No parameter yet. Add one - a contact, a PhysBone, a menu toggle - "
            "then touch the spot to see it move.")
        lay.addWidget(w["none"])
        box = QWidget()
        w["src_lay"] = _vbox(0, 8)
        box.setLayout(w["src_lay"])
        lay.addWidget(box)
        w["src"], w["src_key"] = {}, None

        # -- how it feels (the right column) --------------------------------
        lay = right
        self._coyote_section(lay, "How it feels")
        lo, hi, dflt = limits.RANGES["hz"]
        w["hz"] = ValueSlider("Pulses", lo, hi, dflt, 1, _hz, hue=COYOTE_HUE,
                              on_change=change("hz", int))
        lay.addWidget(w["hz"])
        self._explain(w["hz"], "Pulses",
                      "How many pulses a second. Many feel like a smooth tingle, "
                      "few like single taps - and at the same strength, few feel "
                      "sharper. Change it with the strength low.")
        lo, hi, dflt = limits.RANGES["rise_s"]
        w["rise_s"] = ValueSlider("Fades in over", lo, hi, dflt, 0.1, lambda v: f"{v:.1f} s",
                                  hue=COYOTE_HUE, on_change=change("rise_s"))
        lay.addWidget(w["rise_s"])
        self._explain(w["rise_s"], "Fades in over",
                      "How long the channel takes to climb from nothing to full "
                      "when a touch lands. Stopping is always at once. A slow "
                      "fade takes the jolt out of a sudden touch.")

        # -- the limit ----------------------------------------------------
        self._coyote_section(lay, "Limit")
        lo, hi, dflt = limits.RANGES["limit"]
        w["limit"] = ValueSlider(
            "Never above", lo, hi, dflt, 1,
            lambda v: f"{v:.0f} of {limits.ABS_MAX_STRENGTH}",
            hue=COYOTE_HUE, on_change=lambda v: self._on_coyote_limit(slot, channel, int(v)))
        lay.addWidget(w["limit"])
        self._explain(w["limit"], "Never above",
                      "The most this channel's strength can ever be - 200 is the "
                      "Coyote's full range, so no limit at all, and where it "
                      "starts. Lower it to cap the channel: it is written to the "
                      "Coyote itself, so it caps the wheel too, and the Coyote "
                      "keeps it, also for the DG-Lab app.")
        lay.addWidget(self._coyote_wrap(
            "Written to the Coyote. It caps the wheel too; 200 is no limit."))

        # -- kept by the device, folded ------------------------------------
        arow = _hbox(0, 8)
        lay.addSpacing(2)
        lay.addWidget(card_rule())
        head = QLabel("Advanced")
        head.setObjectName("coyoteSection")
        arow.addWidget(head)
        arow.addStretch(1)
        w["adv_btn"] = mini_button("Show")
        arow.addWidget(w["adv_btn"])
        lay.addLayout(arow)
        adv = QWidget()
        advl = _vbox(0, 8)
        adv.setLayout(advl)
        advl.addWidget(self._coyote_wrap("Kept by the Coyote, also for the DG-Lab app."))
        lo, hi, dflt = limits.RANGES["frequency_balance"]
        w["frequency_balance"] = ValueSlider(
            "Frequency balance", lo, hi, dflt, 1, lambda v: f"{v:.0f}", hue=COYOTE_HUE,
            on_change=change("frequency_balance", int))
        advl.addWidget(w["frequency_balance"])
        self._explain(w["frequency_balance"], "Frequency balance",
                      "The Coyote's own setting for how slow and fast pulses "
                      "compare at one strength: higher makes few pulses a second "
                      "throb harder. The DG-Lab app calls it frequency balance "
                      f"and starts it at {dflt}. Change it with the strength low.")
        lo, hi, dflt = limits.RANGES["intensity_balance"]
        w["intensity_balance"] = ValueSlider(
            "Pulse width balance", lo, hi, dflt, 1, lambda v: f"{v:.0f}", hue=COYOTE_HUE,
            on_change=change("intensity_balance", int))
        advl.addWidget(w["intensity_balance"])
        self._explain(w["intensity_balance"], "Pulse width balance",
                      "The Coyote's own setting for the pulses' width: higher makes "
                      "slow pulses feel stronger. The DG-Lab app's second balance "
                      f"value, {dflt} to start with. Change it with the strength low.")
        adv.hide()
        lay.addWidget(adv)
        w["adv"] = adv

        def fold() -> None:
            # isHidden, not isVisible: the fold's own flag, whether or not
            # the page is on screen right now
            show = adv.isHidden()
            adv.setVisible(show)
            w["adv_btn"].setText("Hide" if show else "Show")
        w["adv_btn"].clicked.connect(lambda _=False: fold())
        self._explain(w["adv_btn"], "Advanced",
                      "The two balance values the Coyote keeps for itself. Most "
                      "people never need them.")
        left.addStretch(1)
        right.addStretch(1)
        return body

    # ---- refresh -------------------------------------------------------

    def _coyote_page_shown(self) -> bool:
        view = getattr(self, "views", {}).get(VIEW_NAME)
        return view is None or view.isVisible()

    def _coyote_tick_status(self) -> None:
        if self._coyote_page_shown():
            self.refresh_coyote_status()

    def _coyote_status(self) -> Optional[Dict[str, Any]]:
        get = getattr(self.controller, "get_coyote_status", None)
        return get() if callable(get) else None

    def refresh_coyote_status(self) -> None:
        if getattr(self, "_coyote_pill", None) is None:
            return
        st = self._coyote_status()
        if not st:
            return
        text, tone, line = link_text(st)
        self._coyote_pill.setText(text)
        self._coyote_pill.setProperty("tone", tone)
        self._repolish(self._coyote_pill)
        self._coyote_info.setText(line)
        self._coyote_info.setVisible(bool(line))
        connected = bool(st.get("connected"))
        busy = bool(st.get("scanning"))
        self._coyote_connect_btn.setEnabled(not busy and bool(st.get("available", True)))
        self._coyote_release_btn.setVisible(connected or bool(st.get("wanted")))
        paused = bool(st.get("paused"))
        self._coyote_stop_btn.setText("Resume" if paused else "Stop")
        if self._coyote_stop_btn.property("paused") != ("true" if paused else "false"):
            self._coyote_stop_btn.setProperty("paused", "true" if paused else "false")
            self._repolish(self._coyote_stop_btn)
        self._coyote_beta_line.setText(BETA_STOPPED if paused else BETA_LINE)
        for ws in self._coyote_slot.values():
            ws["stop"].setText("Resume" if paused else "Stop all")
        slots = st.get("slots") or []
        # swapping only means something with a Coyote in each slot
        self._coyote_swap_btn.setVisible(
            len(slots) >= 2 and all(s.get("address") for s in slots))
        if st.get("antistuck"):
            self._coyote_antistuck.refresh(st["antistuck"])
        self._refresh_coyote_found(st)
        self._is_updating_coyote = True
        try:
            self._coyote_auto.setChecked(bool(st.get("auto_connect")))
            for s in slots:
                self._refresh_coyote_slot(s, bool(st.get("paused")))
        finally:
            self._is_updating_coyote = False

    def _refresh_coyote_found(self, st: Dict[str, Any]) -> None:
        """The found Coyotes no slot holds, each with a button per free
        slot. In address order and rebuilt only when a Coyote comes or goes
        or a slot fills -- never because the signal moved: a row that
        changed places between two looks would put another Coyote under a
        click already on its way. How near each is, is written in its row
        and kept up to date there."""
        found = sorted((st.get("found") or []), key=lambda d: str(d.get("address") or ""))
        free = tuple(s["slot"] for s in (st.get("slots") or []) if not s.get("address"))
        key = (tuple(d.get("address") for d in found), free)
        if key == self._coyote_found_key:
            for d in found:
                label = self._coyote_found_labels.get(d.get("address"))
                if label is not None:
                    label.setText(found_text(d))
            return
        self._coyote_found_key = key
        lay = self._coyote_found_lay
        while lay.count():
            item = lay.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self._coyote_use_btns = {}
        self._coyote_found_labels = {}
        if found:
            lay.addWidget(self._coyote_wrap(
                "Found nearby. Pick yours - each line says how near it is; if "
                "you aren't sure, switch yours off, press Connect and see which "
                "one goes."
                if free else
                "Found nearby, but both slots are taken. Forget one to use another."))
        for d in found:
            row = QWidget()
            rl = _hbox(0, 8)
            row.setLayout(rl)
            label = QLabel(found_text(d))
            label.setObjectName("cardValue")
            self._coyote_found_labels[d.get("address")] = label
            rl.addWidget(label, 1)
            for slot in free:
                b = mini_button(f"Use as Coyote {slot + 1}", role="primary")
                b.clicked.connect(lambda _=False, a=d.get("address"), i=slot:
                                  self._on_coyote_use(a, i))
                rl.addWidget(b)
                self._coyote_use_btns[(d.get("address"), slot)] = b
                self._explain(b, f"Use as Coyote {slot + 1}",
                              "Puts this Coyote in the slot and connects it. It is "
                              "remembered there until you press Forget. Its strength "
                              "is set to 0 first, and the slot's Never above is "
                              "written to it - so make sure it is yours.")
            lay.addWidget(row)
        self._coyote_found.setVisible(bool(found))

    def _refresh_coyote_slot(self, s: Dict[str, Any], paused: bool) -> None:
        i = s["slot"]
        ws = self._coyote_slot.get(i)
        if ws is None:
            return
        text, tone, line = slot_text(s)
        ws["pill"].setText(text)
        ws["pill"].setProperty("tone", tone)
        self._repolish(ws["pill"])
        ws["address"].setText(str(s.get("address") or ""))
        ws["info"].setText(line)
        ws["info"].setVisible(bool(line))
        known = bool(s.get("address")) or bool(s.get("connected"))
        ws["pill"].setVisible(known)     # an empty slot's line says it all
        ws["forget"].setVisible(known)
        ws["stop"].setVisible(known)
        for card in ws["cards"]:
            card.setVisible(known)       # an empty slot shows only where one comes from
        connected = bool(s.get("connected"))
        for c in CHANNELS:
            w = self._coyote_ch.get((i, c))
            ch = (s.get("channels") or {}).get(c) or {}
            if w is None:
                continue
            w["state"] = (ch, connected)
            strength = ch.get("strength")
            shown = ch.get("want") if ch.get("want") is not None else strength
            # nothing past the limit can be asked
            w["strength"].set_range(0, int(ch.get("limit", limits.default("limit"))))
            w["strength"].set_value(shown or 0)
            # not before the Coyote has said its strength is 0: the engine
            # refuses both until then, so nothing fires later by itself
            ready = connected and not paused and not ch.get("zeroing") \
                and strength is not None
            w["strength"].setEnabled(ready)
            w["feel"].setEnabled(ready)
            w["limit"].set_value(float(ch.get("limit", limits.default("limit"))))
            for key in ("rise_s", "hz",
                        "frequency_balance", "intensity_balance"):
                w[key].set_value(float(ch.get(key, limits.default(key))))
            w["on"].setChecked(bool(ch.get("enabled")))
            self._refresh_coyote_sources(i, c, ch, w)

    def _refresh_coyote_live(self) -> None:
        if not getattr(self, "_coyote_ch", None) or not self._coyote_page_shown():
            return
        get = getattr(self.controller, "get_coyote_live", None)
        if not callable(get):
            return
        live = get() or []
        for (i, c), w in self._coyote_ch.items():
            ch, connected = w.get("state") or ({}, False)
            now = live[i][c] if i < len(live) else {}
            w["live"].setText(live_text(ch, now, connected))
            w["meter"].setValue(int(round(float(now.get("out") or 0.0))) if connected else 0)
            per = now.get("sources") or {}
            for sid, s in (w.get("src") or {}).items():
                value = float((per.get(sid) or {}).get("value") or 0.0)
                s["meter"].setValue(int(round(100 * max(0.0, min(1.0, value)))))
            testing = bool(now.get("testing"))
            w["testing"] = testing
            if w["feel"].property("held") != testing:
                w["feel"].setProperty("held", testing)
                w["feel"].setText("Playing… let go to stop" if testing else "Hold to feel")
                self._repolish(w["feel"])

    # ---- handlers ------------------------------------------------------

    def _on_coyote_connect(self) -> None:
        self.controller.coyote_connect_now()
        self.refresh_coyote_status()

    def _on_coyote_use(self, address: str, slot: int) -> None:
        self.controller.coyote_use(address, slot)
        self.refresh_coyote_status()

    def _on_coyote_release(self) -> None:
        self.controller.coyote_disconnect()
        self.refresh_coyote_status()

    def _on_coyote_stop(self) -> None:
        st = self._coyote_status() or {}
        if st.get("paused"):
            self.controller.coyote_resume()
        else:
            self.controller.coyote_stop_all()
        self.refresh_coyote_status()

    def _on_coyote_swap(self) -> None:
        self.controller.coyote_swap_slots()
        self.refresh_coyote_status()

    def _on_coyote_forget(self, slot: int) -> None:
        self.controller.coyote_forget(slot)
        self.refresh_coyote_status()

    def _on_coyote_hold(self, slot: int, channel: str, on: bool) -> None:
        """The test button went down (on) or up (off). Off always goes."""
        self.controller.coyote_feel(slot, channel, bool(on))
        self._refresh_coyote_live()

    def _on_coyote_limit(self, slot: int, channel: str, value: int) -> None:
        """Up or down, all the way to the Coyote's 200: set at once."""
        self.controller.set_coyote_channel(slot, channel, {"limit": int(value)})
        self.refresh_coyote_status()

    # ---- a parameter that plays a channel -----------------------------

    def _build_coyote_source(self, slot: int, channel: str, sid: str) -> Dict[str, Any]:
        """One parameter's card: Float or Bool at its top, and below it the
        settings that kind has -- Starts at and Sensitivity for a Float;
        While on or Pulse, Intensity and Pulse length for a Bool."""
        set_src = lambda changes, guess=False: self._on_coyote_source(  # noqa: E731
            slot, channel, sid, changes, guess)
        card = QFrame()
        card.setObjectName("paramCard")
        card.setProperty("hue", COYOTE_HUE)
        lay = _vbox(0, 6)
        lay.setContentsMargins(10, 8, 8, 10)
        card.setLayout(lay)
        s: Dict[str, Any] = {"card": card}

        top = _hbox(0, 8)
        kind, s["kind"] = segmented(["Float", "Bool"], COYOTE_HUE,
                                    lambda i: set_src({"kind": limits.KINDS[i]}))
        top.addWidget(kind)
        self._explain(kind, "Float or Bool",
                      "What the parameter is. Float: a value from 0 to full - a "
                      "contact's closeness, a PhysBone's stretch, a radial. Bool: "
                      "on or off - a contact that is touched or not, a toggle. "
                      "Pick… sets it from what your avatar sends.")
        s["check"] = state_pill("", "idle")
        s["check"].hide()
        top.addWidget(s["check"])
        top.addStretch(1)
        s["remove"] = mini_button("Remove")
        s["remove"].clicked.connect(
            lambda _=False: self._on_coyote_remove_source(slot, channel, sid))
        top.addWidget(s["remove"])
        self._explain(s["remove"], "Remove",
                      "Takes this parameter off the channel. Ctrl+Z brings it back.")
        lay.addLayout(top)

        prow = QWidget()
        pl = _hbox(0, 6)
        prow.setLayout(pl)
        s["param"] = QLineEdit()
        s["param"].setPlaceholderText("an avatar parameter")
        # editingFinished, not textChanged: a half-typed name isn't saved
        s["param"].editingFinished.connect(
            lambda: None if self._is_updating_coyote else set_src(
                {"parameter": strip_param_prefix(s["param"].text().strip())}))
        pl.addWidget(s["param"], 1)
        pick = QPushButton("Pick…")
        pick.setFixedHeight(BTN_HEIGHT_SMALL)
        pick.setProperty("role", "secondary")
        pick.clicked.connect(lambda _=False: self._pick_coyote_parameter(slot, channel, sid))
        pl.addWidget(pick)
        lay.addWidget(prow)
        self._explain(prow, "Parameter",
                      "The parameter on your avatar. Pick… lists what your avatar "
                      "sends right now, with live values - touch the spot and "
                      "watch which one moves - or type a name.")
        nrow = _hbox(0, 8)
        nrow.addWidget(self._coyote_wrap("Now"))
        s["meter"] = QProgressBar()
        s["meter"].setRange(0, 100)
        s["meter"].setTextVisible(False)
        nrow.addWidget(s["meter"], 1)
        lay.addLayout(nrow)
        self._explain(s["meter"], "Now",
                      "What the parameter reads right now: from 0 to full for a "
                      "Float, empty or full for a Bool.")

        # a Float's settings
        fbox = QWidget()
        fl = _vbox(0, 6)
        fbox.setLayout(fl)
        lo, hi, dflt = limits.RANGES["threshold"]
        s["threshold"] = ValueSlider("Starts at", lo, hi, dflt, 0.05, lambda v: f"{v:.2f}",
                                     hue=COYOTE_HUE,
                                     on_change=lambda v: set_src({"threshold": float(v)}))
        fl.addWidget(s["threshold"])
        self._explain(s["threshold"], "Starts at",
                      "Below this the parameter does nothing. Use it to ignore "
                      "the far edge of a contact's reach.")
        lo, hi, dflt = limits.RANGES["gain"]
        s["gain"] = ValueSlider("Sensitivity", lo, hi, dflt, 0.1, lambda v: f"× {v:.1f}",
                                hue=COYOTE_HUE,
                                on_change=lambda v: set_src({"gain": float(v)}))
        fl.addWidget(s["gain"])
        self._explain(s["gain"], "Sensitivity",
                      "How fast it climbs to full once past Starts at: (value - "
                      "Starts at) × sensitivity.")
        lay.addWidget(fbox)
        s["float_box"] = fbox

        # a Bool's settings
        bbox = QWidget()
        bl = _vbox(0, 6)
        bbox.setLayout(bl)
        mode, s["mode"] = segmented(["While on", "Pulse"], COYOTE_HUE,
                                    lambda i: set_src({"mode": limits.BOOL_MODES[i]}))
        bl.addWidget(mode, 0, Qt.AlignLeft)
        self._explain(mode, "While on or Pulse",
                      "While on: it plays for as long as the parameter is on. "
                      "Pulse: each time it comes on, it plays for the Pulse "
                      "length, however long it stays on - a boop, a tap.")
        lo, hi, dflt = limits.RANGES["level"]
        s["level"] = ValueSlider("Intensity", lo, hi, dflt, 5, lambda v: f"{v:.0f} %",
                                 hue=COYOTE_HUE,
                                 on_change=lambda v: set_src({"level": int(v)}))
        bl.addWidget(s["level"])
        self._explain(s["level"], "Intensity",
                      "How much of the strength plays while it is on.")
        lo, hi, dflt = limits.RANGES["burst_s"]
        s["burst_s"] = ValueSlider("Pulse length", lo, hi, dflt, 0.1, lambda v: f"{v:.1f} s",
                                   hue=COYOTE_HUE,
                                   on_change=lambda v: set_src({"burst_s": float(v)}))
        bl.addWidget(s["burst_s"])
        self._explain(s["burst_s"], "Pulse length",
                      "How long a Pulse plays each time the parameter comes on.")
        lay.addWidget(bbox)
        s["bool_box"] = bbox
        return s

    def _refresh_coyote_sources(self, slot: int, channel: str, ch: Dict[str, Any],
                                w: Dict[str, Any]) -> None:
        """The channel's parameter cards: rebuilt only when one is added or
        removed (never because a kind changed, so nothing moves under the
        pointer), then filled in."""
        sources = list(ch.get("sources") or [])
        key = tuple(src.get("id") for src in sources)
        if key != w["src_key"]:
            w["src_key"] = key
            lay = w["src_lay"]
            while lay.count():
                item = lay.takeAt(0)
                if item.widget() is not None:
                    item.widget().deleteLater()
            w["src"] = {}
            for src in sources:
                s = self._build_coyote_source(slot, channel, src["id"])
                w["src"][src["id"]] = s
                lay.addWidget(s["card"])
        w["none"].setVisible(not sources)
        w["add"].setEnabled(len(sources) < limits.MAX_SOURCES)
        enabled = bool(ch.get("enabled"))
        check = getattr(self.controller, "get_coyote_sources_found", None)
        found_by_id = (check(slot, channel) if callable(check) else None) or {}
        for src in sources:
            s = w["src"].get(src["id"])
            if s is None:
                continue
            is_bool = src.get("kind") == "bool"
            s["kind"].button(1 if is_bool else 0).setChecked(True)
            s["float_box"].setVisible(not is_bool)
            s["bool_box"].setVisible(is_bool)
            burst = src.get("mode") == "burst"
            s["mode"].button(1 if burst else 0).setChecked(True)
            s["burst_s"].setVisible(burst)
            if not s["param"].hasFocus():
                s["param"].setText(str(src.get("parameter", "")))
            for k in ("threshold", "gain", "level", "burst_s"):
                s[k].set_value(float(src.get(k, limits.default(k))))
                s[k].setEnabled(enabled)
            found = found_by_id.get(src["id"])
            if found is None:
                s["check"].hide()
            else:
                s["check"].setText("On your avatar" if found else "Not on your avatar")
                s["check"].setProperty("tone", "ok" if found else "err")
                self._repolish(s["check"])
                s["check"].show()

    def _on_coyote_source(self, slot: int, channel: str, sid: str,
                          changes: Dict[str, Any], guess: bool = False) -> None:
        if self._is_updating_coyote:
            return
        self.controller.set_coyote_source(slot, channel, sid, changes, guess)
        self.refresh_coyote_status()

    def _on_coyote_add_source(self, slot: int, channel: str) -> None:
        self.controller.coyote_add_source(slot, channel)
        self.refresh_coyote_status()

    def _on_coyote_remove_source(self, slot: int, channel: str, sid: str) -> None:
        self.controller.coyote_remove_source(slot, channel, sid)
        self.refresh_coyote_status()

    def _pick_coyote_parameter(self, slot: int, channel: str, sid: str) -> None:
        """The shared live-parameter picker. Wildcards are off: the router
        looks the name up exactly, so a pattern would never match. What is
        picked also sets Float or Bool from the value the avatar sends."""
        def on_pick(addr):
            bare = strip_param_prefix(addr)
            if not bare:
                return
            self.controller.set_coyote_source(slot, channel, sid, {"parameter": bare}, True)
            self.refresh_coyote_status()

        open_osc_variable_picker(
            (getattr(self, "dialog_parent", None) or self.window), on_pick,
            allow_wildcards=False,
            title=f"Pick a parameter for Coyote {slot + 1}, channel {channel}",
            subtitle="Pick the avatar parameter that should play this channel "
                     "(double-click to choose) or type one. Values update live - "
                     "touch the spot to find it.")
