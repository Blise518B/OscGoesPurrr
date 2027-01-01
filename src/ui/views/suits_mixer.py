"""The Suits page's mixer: what plays a bHaptics dot besides its own touch
(suit_mixer.py). Two pieces:

  * MixerCard -- opens beside her, in place of the part's and the muscle's
    cards, for a right click on a dot (or the part card's button): the dots
    it plays, how much of their own touch stays, whether everything adds up
    or the strongest wins, and a box per source -- a PhysBone, a Float or a
    Bool -- with its own amount and what it reads right now;
  * MixerRow  -- the line under her that lists every mixer, and offers one
    for the PhysBones the avatar has on its chest.

Cards only draw and call back with primitive values, like suits_cards.py's;
suits.py wires them to the controller. A mixer with no source yet is not
stored: the card then shows its dots and Add source, nothing else.
"""

from functools import partial
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QLabel, QLineEdit, QProgressBar, QPushButton, QWidget

import suit_mixer
from ui.layout_helpers import FlowLayout, clear_layout, hbox, vbox
from ui.theme import BHAPTICS_HUE
from ui.views.card_parts import segmented
from ui.views.pishock_cards import ValueSlider, mini_button, state_pill
from ui.views.suits_cards import _card, _head, _hint, _pct
from ui.widgets import ToggleSwitch

MIXER_W = 300
_KINDS = ("PhysBone", "Float", "Bool")
_WHATS = ("Stretch", "Squish", "Angle", "Grabbed")
_MIXES = ("Add up", "Strongest")

Explain = Callable[[QWidget, str, str], None]


class SourceBox(QFrame):
    """One source: what it is, its name, what it reads now, its amount; the
    finer settings folded."""

    def __init__(self, source_id: str, on_change: Callable[..., None],
                 on_pick: Callable[[str], None], on_remove: Callable[[str], None],
                 on_hold: Callable[[str, bool], None], explain: Explain):
        super().__init__()
        self.sid = source_id
        self._filling = False
        self.setObjectName("mixSource")
        change = lambda **c: None if self._filling else on_change(self.sid, **c)  # noqa: E731
        lay = vbox(0, 6)
        lay.setContentsMargins(8, 8, 8, 8)
        self.setLayout(lay)

        top = hbox(0, 6)
        kind, self.kind = segmented(list(_KINDS), BHAPTICS_HUE,
                                    lambda i: change(kind=suit_mixer.KINDS[i]))
        top.addWidget(kind)
        explain(kind, "PhysBone, Float or Bool",
                "What plays it. <b>PhysBone</b>: a bone someone can pull, by the "
                "name in its Parameter field. <b>Float</b>: a value from 0 to full, "
                "like how close a contact is. <b>Bool</b>: on or off, like a touch. "
                "Pick… sets it from what your avatar has.")
        top.addStretch(1)
        self.remove = mini_button("Remove")
        self.remove.clicked.connect(lambda _=False: on_remove(self.sid))
        explain(self.remove, "Remove",
                "Takes this source out of the mix. The last one takes the mixer "
                "with it. Ctrl+Z brings it back.")
        top.addWidget(self.remove)
        lay.addLayout(top)

        row = hbox(0, 6)
        self.name = QLineEdit()
        # editingFinished, not textChanged: a half-typed name isn't saved
        self.name.editingFinished.connect(lambda: self._named(on_change))
        row.addWidget(self.name, 1)
        self.pick = mini_button("Pick…")
        self.pick.clicked.connect(lambda _=False: on_pick(self.sid))
        row.addWidget(self.pick)
        lay.addLayout(row)
        explain(self.name, "Name",
                "The parameter on your avatar, or a PhysBone's own name: MPB_L "
                "for MPB_L_Stretch. Type it, or use Pick…. A PhysBone has one only "
                "when its Parameter field is filled in in Unity.")
        explain(self.pick, "Pick…",
                "Lists what your avatar has right now, PhysBones first, with live "
                "values: pull the bone and watch which one moves.")
        self.check = state_pill("Not on your avatar", "err")
        self.check.hide()
        lay.addWidget(self.check, 0, Qt.AlignLeft)
        explain(self.check, "Not on your avatar",
                "The avatar you wear has no parameter of this name. A mixer with "
                "none of its sources there is passed over: its dots play their own "
                "touch as usual.")

        self.what_row, self.what = segmented(
            list(_WHATS), BHAPTICS_HUE,
            lambda i: change(what=suit_mixer.WHATS[i], held_only=suit_mixer.WHATS[i] == "Angle"))
        lay.addWidget(self.what_row, 0, Qt.AlignLeft)
        explain(self.what_row, "What it follows",
                "<b>Stretch</b>: how far the bone is pulled out. <b>Squish</b>: how "
                "far it is pressed in. <b>Angle</b>: how far it is bent. "
                "<b>Grabbed</b>: on while someone holds it.")

        now = hbox(0, 8)
        label = QLabel("Now")
        label.setProperty("muted", "true")
        now.addWidget(label)
        self.meter = QProgressBar()
        self.meter.setRange(0, 100)
        self.meter.setTextVisible(False)
        now.addWidget(self.meter, 1)
        self.held = QLabel("")
        self.held.setProperty("role", "live")
        now.addWidget(self.held)
        lay.addLayout(now)
        explain(self.meter, "Now",
                "What it reads on your avatar this moment, before the settings "
                "below. It works without the suit connected. <b>held</b>: someone "
                "has the PhysBone. <b>anti-stuck</b>: it hasn't moved for so long that "
                "the suit's Anti-stuck let go of it; it plays again when it moves.")

        self.level = ValueSlider("Amount", *suit_mixer.RANGES["level"], 5, _pct,
                                 hue=BHAPTICS_HUE, on_change=lambda v: change(level=int(v)))
        lay.addWidget(self.level)
        explain(self.level, "Amount",
                "How much this source plays at its fullest. A Bool plays this "
                "much while it is on. Like a touch, one that stays on for long "
                "fades out: that's the suit's Anti-stuck.")

        foot = hbox(0, 6)
        self.feel = mini_button("Hold to feel")
        self.feel.pressed.connect(lambda: on_hold(self.sid, True))
        self.feel.released.connect(lambda: on_hold(self.sid, False))
        foot.addWidget(self.feel)
        explain(self.feel, "Hold to feel",
                "Plays this source at its fullest while you hold the button, for "
                "up to 5 s, on every dot of the mixer.")
        foot.addStretch(1)
        self.fine_btn = mini_button("Fine-tune ▸")
        self.fine_btn.clicked.connect(lambda _=False: self.set_fine(self.fine.isHidden()))
        foot.addWidget(self.fine_btn)
        explain(self.fine_btn, "Fine-tune",
                "Starts at, Sensitivity and, for a PhysBone, Only while grabbed.")
        lay.addLayout(foot)

        self.fine = QWidget()
        fl = vbox(0, 6)
        self.fine.setLayout(fl)
        self.threshold = ValueSlider("Starts at", *suit_mixer.RANGES["threshold"], 0.01, _pct100,
                                     hue=BHAPTICS_HUE, on_change=lambda v: change(threshold=float(v)))
        fl.addWidget(self.threshold)
        explain(self.threshold, "Starts at",
                "Below this it plays nothing. Raise it for a bone that is never "
                "quite still.")
        self.gain = ValueSlider("Sensitivity", *suit_mixer.RANGES["gain"], 0.1,
                                lambda v: f"× {v:.1f}", hue=BHAPTICS_HUE,
                                on_change=lambda v: change(gain=float(v)))
        fl.addWidget(self.gain)
        explain(self.gain, "Sensitivity",
                "How fast it gets to full once past Starts at. A bone that never "
                "reads more than a third needs about × 3.")
        self.held_only = ToggleSwitch("Only while grabbed")
        self.held_only.toggled.connect(lambda on: change(held_only=bool(on)))
        fl.addWidget(self.held_only)
        explain(self.held_only, "Only while grabbed",
                "Counts only while someone holds the bone, so it doesn't play when "
                "the bone swings by itself. On by default for Angle.")
        self.fine.hide()
        lay.addWidget(self.fine)

    def _named(self, on_change: Callable[..., None]) -> None:
        typed = self.name.text().strip()
        self.name.setModified(False)        # show_source may write it as it's stored
        if not self._filling and typed != self._shown_name:
            on_change(self.sid, parameter=typed)

    _shown_name = ""

    def set_fine(self, is_open: bool) -> None:
        self.fine.setVisible(is_open)
        self.fine_btn.setText("Fine-tune ▾" if is_open else "Fine-tune ▸")

    def sliders(self) -> Tuple[ValueSlider, ...]:
        return self.level, self.threshold, self.gain

    def show_source(self, s: Dict[str, Any], found: Optional[bool]) -> None:
        kind = s.get("kind")
        switch = suit_mixer.is_switch(s)
        self._filling = True
        try:
            self.kind.button(suit_mixer.KINDS.index(kind)).setChecked(True)
            self.what.button(suit_mixer.WHATS.index(s.get("what"))).setChecked(True)
            self._shown_name = str(s.get("parameter") or "")
            if not self.name.isModified():      # not under someone typing
                self.name.setText(self._shown_name)
            self.name.setPlaceholderText("a PhysBone's Parameter" if kind == "physbone"
                                         else "an avatar parameter")
            self.level.set_value(float(s.get("level", 100)))
            self.threshold.set_value(float(s.get("threshold", 0.0)))
            self.gain.set_value(float(s.get("gain", 1.0)))
            self.held_only.setChecked(bool(s.get("held_only")))
        finally:
            self._filling = False
        self.what_row.setVisible(kind == "physbone")
        self.held_only.setVisible(kind == "physbone")
        self.check.setVisible(found is False)
        self.feel.setEnabled(True)
        # on or off has nothing to fine-tune
        self.fine_btn.setVisible(not switch)
        if switch and not self.fine.isHidden():
            self.set_fine(False)

    def show_live(self, live: Optional[Dict[str, Any]]) -> None:
        value = int(round(100 * float((live or {}).get("value", 0.0))))
        if self.meter.value() != value:
            self.meter.setValue(value)
        self.held.setText("anti-stuck" if (live or {}).get("stuck")
                          else "held" if (live or {}).get("held") else "")


def _pct100(v: float) -> str:
    return f"{100 * v:.0f} %"


class MixerCard(QFrame):
    """The mixer open beside her."""

    def __init__(self, on_back: Callable[[], None], on_choose: Callable[[bool], None],
                 on_patch: Callable[[], None], on_mixer: Callable[..., None],
                 on_add: Callable[[], None], on_remove: Callable[[], None],
                 on_source: Callable[..., None], on_pick: Callable[[str, str], None],
                 on_source_remove: Callable[[str, str], None],
                 on_source_hold: Callable[[str, str, bool], None], explain: Explain):
        """What changes a mixer or a source is called with the mixer's id
        first: the one the control was made for, whatever is open by the time
        a slider saves or Ctrl+Z moves it."""
        super().__init__()
        self._filling = False
        self._explain = explain
        self._source_calls = (on_source, on_pick, on_source_remove, on_source_hold)
        self.mixer_id = ""
        self.frame, lay = _card(BHAPTICS_HUE)
        self.frame.setFixedWidth(MIXER_W)
        outer = vbox(0, 0)
        outer.addWidget(self.frame)
        self.setLayout(outer)
        self.title = _head(lay, "Mixer", BHAPTICS_HUE)

        nav = hbox(0, 6)
        self.back = mini_button("Back")
        self.back.clicked.connect(lambda _=False: on_back())
        nav.addWidget(self.back)
        explain(self.back, "Back",
                "To the part's own card: its strength, its On / Off. The mixer stays "
                "as it is.")
        self.choose = mini_button("Choose dots")
        self.choose.setCheckable(True)
        self.choose.toggled.connect(
            lambda on: None if self._filling else on_choose(bool(on)))
        nav.addWidget(self.choose)
        explain(self.choose, "Choose dots",
                "Then click dots on her to put them in this mixer or take them "
                "out. Press it again when you're done. A dot is in one mixer only.")
        nav.addStretch(1)
        lay.addLayout(nav)
        self.patch = mini_button("")
        self.patch.clicked.connect(lambda _=False: on_patch())
        lay.addWidget(self.patch, 0, Qt.AlignLeft)
        explain(self.patch, "The whole patch",
                "Puts every dot around this one in the mixer.")
        self.note = _hint()
        lay.addWidget(self.note)

        self.mix_box = QWidget()
        ml = vbox(0, 6)
        self.mix_box.setLayout(ml)
        self._on_mixer = on_mixer
        self._touch_lay = vbox(0, 0)
        ml.addLayout(self._touch_lay)
        self._new_touch("")
        mix, self.mix = segmented(list(_MIXES), BHAPTICS_HUE,
                                  lambda i: on_mixer(self.mixer_id, mix=suit_mixer.MIXES[i]))
        ml.addWidget(mix, 0, Qt.AlignLeft)
        explain(mix, "Add up or Strongest",
                "<b>Add up</b>: the touch and every source together, up to full. "
                "<b>Strongest</b>: only the strongest of them plays.")
        lay.addWidget(self.mix_box)

        self._boxes_lay = vbox(0, 8)
        lay.addLayout(self._boxes_lay)
        self.boxes: Dict[str, SourceBox] = {}

        self.add = mini_button("+ Add source", role="primary")
        self.add.clicked.connect(lambda _=False: on_add())
        lay.addWidget(self.add, 0, Qt.AlignLeft)
        explain(self.add, "Add source",
                "Pick something on your avatar that plays these dots too: a PhysBone "
                "being pulled, or another contact. Or type a name there, for an "
                "avatar you aren't wearing now.")
        self.hint = _hint()
        lay.addWidget(self.hint)
        self.remove = mini_button("Remove mixer", role="ghost")
        self.remove.clicked.connect(lambda _=False: on_remove())
        lay.addWidget(self.remove, 0, Qt.AlignLeft)
        explain(self.remove, "Remove mixer",
                "Its dots play their own touch again, at full. Ctrl+Z brings the "
                "mixer back.")

    def _new_touch(self, mid: str) -> None:
        """The slider for the dots' own touch. Each mixer gets its own, as
        each source has its own box: Ctrl+Z moves the control a step was made
        with, and one shared by all would write it to the mixer open now."""
        clear_layout(self._touch_lay)
        self.touch = ValueSlider(
            "Its own touch", *suit_mixer.RANGES["touch"], 5, _pct, hue=BHAPTICS_HUE,
            on_change=lambda v: self._on_mixer(mid, touch=int(v)))
        self._touch_lay.addWidget(self.touch)
        self._explain(self.touch, "Its own touch",
                      "How much the dot's own contact plays, the one it reacts to without "
                      "a mixer. A contact is all or nothing, so at 100 % a touched dot is "
                      "full and the sources can't add anything; at 50 % they have room. "
                      "<b>Feel touches from</b> counts for this only: a PhysBone doesn't "
                      "say who is pulling.")

    def flush(self) -> None:
        """Save what a slider still waits with: the card is about to show
        another mixer, or none."""
        self.touch.flush()
        for box in self.boxes.values():
            for slider in box.sliders():
                slider.flush()

    def show_mixer(self, mixer: Dict[str, Any], back: str, patch: str = "",
                   choosing: bool = False, note: str = "", owo_on: bool = False,
                   hidden: str = "") -> None:
        """`mixer`: as get_suit_mixers lists it, or {"points": [...]} for one
        that isn't stored yet. `back`: the part Back goes to. `patch`: the
        button that puts the whole patch in ("" when it's in). `note`: why
        the last click did nothing. `hidden`: the part it is on, when she
        doesn't show it."""
        mid = str(mixer.get("id") or "")
        sources: Sequence[Dict[str, Any]] = mixer.get("sources") or ()
        self._show_boxes(mid, [s["id"] for s in sources])
        self.mixer_id = mid
        points = mixer.get("points") or []
        self._filling = True
        try:
            self.title.setText(suit_mixer.label_of(points))
            self.choose.setChecked(choosing)
        finally:
            self._filling = False
        self.back.setText(f"‹ {back}")
        self.choose.setText("Done" if choosing else "Choose dots")
        self.choose.setEnabled(choosing or not hidden)
        self.patch.setVisible(bool(patch))
        self.patch.setText(patch)
        self.note.setVisible(choosing)
        self.note.setText(note or "Click dots on her to put them in or take them out.")
        self.mix_box.setVisible(bool(sources))
        self.touch.name_label.setText("Its own touch" if len(points) == 1 else "Their own touch")
        if sources:
            self.touch.set_value(float(mixer.get("touch", 50)))
            self.mix.button(suit_mixer.MIXES.index(mixer.get("mix"))).setChecked(True)
        found = mixer.get("found") or {}
        for s in sources:
            self.boxes[s["id"]].show_source(s, found.get(s["id"]))
        self.add.setEnabled(len(sources) < suit_mixer.MAX_SOURCES)
        self.remove.setVisible(bool(sources))
        which = "This dot plays its" if len(points) == 1 else "These dots play their"
        if not sources:
            hint = (f"{which} own touch. Add a source, and that plays too: a PhysBone "
                    "being pulled, a Float or a Bool.")
        elif mixer.get("on") is False:
            hint = ("The avatar you wear has none of these, so the mixer waits: the "
                    "dots play their own touch.")
        else:
            hint = "OWO never plays a mixer, only the touch itself." if owo_on else ""
        if hidden:
            hint = (f"{hidden} isn't ticked under You have, so she doesn't show it. {hint}"
                    ).strip()
        self.hint.setText(hint)
        self.hint.setVisible(bool(hint))

    def _show_boxes(self, mid: str, ids: List[str]) -> None:
        """A box per source, made anew only when one comes or goes."""
        if mid == self.mixer_id and ids == list(self.boxes):
            return
        self.flush()
        if mid != self.mixer_id:
            self._new_touch(mid)
        was_open = {sid for sid, b in self.boxes.items()
                    if mid == self.mixer_id and not b.fine.isHidden()}
        clear_layout(self._boxes_lay)
        self.boxes = {}
        calls = [partial(call, mid) for call in self._source_calls]
        for sid in ids:
            box = SourceBox(sid, *calls, self._explain)
            box.set_fine(sid in was_open)
            self.boxes[sid] = box
            self._boxes_lay.addWidget(box)

    def show_live(self, live: Dict[str, Dict[str, Any]]) -> None:
        for sid, box in self.boxes.items():
            box.show_live(live.get(sid))


class MixerRow(QWidget):
    """Every mixer as a chip ("Left chest"), the open one checked; how to
    make one while there is none; and a button for each offer."""

    EMPTY = ("None yet. Right-click a dot to have something else play it too: a "
             "PhysBone being pulled, a Float, a Bool.")

    def __init__(self, on_pick: Callable[[str], None],
                 on_offer: Callable[[], None]):
        super().__init__()
        self._on_pick = on_pick
        lay = vbox(0, 6)
        self.setLayout(lay)
        self._chips_box = QWidget()
        self._flow = FlowLayout(margin=0, h_spacing=6, v_spacing=6)
        self._chips_box.setLayout(self._flow)
        lay.addWidget(self._chips_box)
        self.chips: Dict[str, QPushButton] = {}
        self.empty = _hint()
        self.empty.setText(self.EMPTY)
        lay.addWidget(self.empty)
        self.offer = QWidget()
        ol = hbox(0, 8)
        self.offer.setLayout(ol)
        self.offer_text = _hint()
        ol.addWidget(self.offer_text, 1)
        self.offer_btn = mini_button("Set them up")
        self.offer_btn.clicked.connect(lambda _=False: on_offer())
        ol.addWidget(self.offer_btn, 0, Qt.AlignTop)
        lay.addWidget(self.offer)
        self.offer.hide()

    def set_mixers(self, mixers: Iterable[Dict[str, Any]]) -> None:
        mixers = list(mixers)
        ids = [m["id"] for m in mixers]
        if ids != list(self.chips):
            clear_layout(self._flow)
            self.chips = {}
            for mid in ids:
                chip = QPushButton()
                chip.setCheckable(True)
                chip.setProperty("role", "chip")
                chip.setProperty("hue", BHAPTICS_HUE)
                chip.setCursor(Qt.PointingHandCursor)
                chip.clicked.connect(lambda _=False, i=mid: self._on_pick(i))
                self._flow.addWidget(chip)
                self.chips[mid] = chip
        for m in mixers:
            text = str(m.get("label") or "")
            self.chips[m["id"]].setText(text if m.get("on", True)
                                        else f"{text} — not on this avatar")
        self._chips_box.setVisible(bool(mixers))
        self.empty.setVisible(not mixers)

    def set_picked(self, mixer_id: str) -> None:
        for mid, chip in self.chips.items():
            chip.setChecked(mid == mixer_id)

    def set_offers(self, offers: Sequence[Dict[str, Any]]) -> None:
        self.offer.setVisible(bool(offers))
        if not offers:
            return
        bones = [suit_mixer.bare(b) for o in offers for b in o["bones"]]
        named = bones[0] if len(bones) == 1 else f"{', '.join(bones[:-1])} and {bones[-1]}"
        where = " and ".join(o["label"].lower() for o in offers)
        self.offer_text.setText(
            f"Your avatar has the PhysBone{'s' if len(bones) > 1 else ''} {named}: "
            f"feel a pull on the {where}.")
        self.offer_btn.setText("Set it up" if len(offers) == 1 else "Set both up")
