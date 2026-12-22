"""Every drag starts through ui/drag_guard.run_drag. On Windows Qt only ends
a drag once it has seen a button held and then let go, so one whose button
came up in the instant it started ran on with nothing held -- the dragged
card glued to the pointer, and the next click dropping it instead of
clicking (a friend's report). The guard doesn't start a mouse's drag with no
button held, and cancels a running one that has had none for a moment."""

import re
import sys
import time
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPointF, Qt
from PySide6.QtGui import QInputDevice, QMouseEvent, QPointingDevice
from PySide6.QtWidgets import QApplication, QTreeWidgetItem

from ui import drag_guard
from ui.drag_guard import LET_GO_S, LetGo, run_drag
from ui.views import param_cards
from ui.views.param_cards import ParamCard, ParamTree

SRC = Path(drag_guard.__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication(sys.argv[:1])


def pump(seconds, until=lambda: False):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not until():
        QCoreApplication.processEvents()
        time.sleep(0.005)


def mouse_move(pos=QPointF(60, 12), buttons=Qt.LeftButton, device=None):
    args = [QEvent.MouseMove, pos, pos, Qt.NoButton, buttons, Qt.NoModifier]
    return QMouseEvent(*args, device) if device is not None else QMouseEvent(*args)


# An event only points at its device. One the test made and then dropped is
# gone while its event still points there: Windows read the freed memory
# without complaint, Linux stopped the whole run on it. So they are kept.
_DEVICES = []


def touch_screen():
    device = QPointingDevice("test touch screen", 4242, QInputDevice.DeviceType.TouchScreen,
                             QPointingDevice.PointerType.Finger,
                             QInputDevice.Capability.Position, 10, 0)
    _DEVICES.append(device)
    return device


class Drag:
    """What run_drag needs of a QDrag; `during` stands for Windows' drag loop."""

    def __init__(self, during=None, result=Qt.MoveAction):
        self.runs, self.cleared, self.actions = 0, False, None
        self._during, self._result = during, result

    def exec(self, actions):
        self.runs += 1
        self.actions = actions
        if self._during is not None:
            self._during()
        return self._result

    def deleteLater(self):  # noqa: N802
        self.cleared = True


@pytest.fixture
def windows(monkeypatch):
    """The guard as on Windows, with the buttons and the cancel in our hands."""
    state = {"held": True, "shown": True, "cancels": []}
    monkeypatch.setattr(drag_guard, "_WINDOWS", True)
    monkeypatch.setattr(drag_guard, "_button_held", lambda: state["held"])
    monkeypatch.setattr(drag_guard, "_pointer_shown", lambda: state["shown"])
    monkeypatch.setattr(drag_guard, "_cancel", lambda: state["cancels"].append(time.monotonic()))
    return state


# --- how long is "let go" ----------------------------------------------------------

def test_a_button_held_never_cancels():
    watch = LetGo()
    assert not any(watch.look(True, t) for t in (0.0, 0.5, 5.0, 500.0))


def test_the_first_look_without_a_button_never_cancels():
    """For one look an ordinary drop reads the same -- however late it comes."""
    watch = LetGo()
    watch.look(True, 0.0)
    assert not watch.look(False, 99.0)


def test_nothing_held_for_long_enough_cancels():
    watch = LetGo()
    assert not watch.look(False, 10.0)
    assert not watch.look(False, 10.0 + LET_GO_S / 2)
    assert watch.look(False, 10.0 + LET_GO_S)
    assert watch.look(False, 10.0 + LET_GO_S * 3)      # and it stays cancelled


def test_a_button_seen_again_starts_the_count_over():
    watch = LetGo()
    watch.look(False, 0.0)
    watch.look(True, LET_GO_S)
    assert not watch.look(False, LET_GO_S * 2)
    assert not watch.look(False, LET_GO_S * 2.5)
    assert watch.look(False, LET_GO_S * 3.5)


# --- starting a drag ---------------------------------------------------------------

def test_off_windows_it_is_the_plain_drag(qapp, monkeypatch):
    def never():
        raise AssertionError("no Windows calls anywhere else")
    monkeypatch.setattr(drag_guard, "_WINDOWS", False)
    monkeypatch.setattr(drag_guard, "_button_held", never)
    monkeypatch.setattr(drag_guard, "_pointer_shown", never)
    drag = Drag(result=Qt.CopyAction)
    assert run_drag(drag, Qt.CopyAction, mouse_move()) == Qt.CopyAction
    assert (drag.runs, drag.actions, drag.cleared) == (1, Qt.CopyAction, False)


def test_a_mouse_drag_with_the_button_already_up_is_not_started(qapp, windows):
    windows["held"] = False
    drag = Drag()
    assert run_drag(drag, Qt.MoveAction, mouse_move()) == Qt.IgnoreAction
    assert drag.runs == 0
    assert drag.cleared                    # Qt only clears away a drag it ran


def test_a_mouse_drag_with_the_button_held_runs(qapp, windows):
    drag = Drag(result=Qt.MoveAction)
    assert run_drag(drag, Qt.MoveAction, mouse_move()) == Qt.MoveAction
    assert (drag.runs, drag.cleared) == (1, False)


def test_touch_and_pen_start_with_no_button_held(qapp, windows):
    """Qt presses the mouse button for them once the drag has begun."""
    windows["held"] = False
    finger, touch = Drag(), mouse_move(device=touch_screen())
    assert touch.deviceType() == QInputDevice.DeviceType.TouchScreen
    run_drag(finger, Qt.MoveAction, touch)
    assert finger.runs == 1
    windows["shown"] = False               # Windows has put the mouse pointer away
    hidden = Drag()
    run_drag(hidden, Qt.MoveAction, mouse_move())
    assert hidden.runs == 1


def test_a_drag_nobody_can_vouch_for_starts_as_it_always_did(qapp, windows):
    windows["held"] = False
    unknown, odd = Drag(), Drag()
    run_drag(unknown, Qt.CopyAction)
    run_drag(odd, Qt.CopyAction, object())
    assert (unknown.runs, odd.runs) == (1, 1)


# --- a drag that is running ---------------------------------------------------------

def test_a_running_drag_with_nothing_held_is_cancelled(qapp, windows):
    """The stuck drag: the button came up before Qt ever saw it held."""
    windows["held"] = False
    began = time.monotonic()
    drag = Drag(during=lambda: pump(3.0, until=lambda: windows["cancels"]))
    run_drag(drag, Qt.MoveAction)
    assert windows["cancels"], "the drag was left running"
    assert LET_GO_S <= windows["cancels"][0] - began < 1.5


def test_a_drag_held_still_is_left_alone(qapp, windows):
    drag = Drag(during=lambda: pump(LET_GO_S * 3))
    run_drag(drag, Qt.MoveAction)
    assert not windows["cancels"]


def test_an_ordinary_drop_is_not_turned_into_a_cancel(qapp, windows):
    """Held, let go, and Qt ends the drag on its next look."""
    def loop():
        pump(LET_GO_S * 2)
        windows["held"] = False
        pump(LET_GO_S / 2)
    run_drag(Drag(during=loop), Qt.MoveAction)
    assert not windows["cancels"]


def test_the_watching_ends_with_the_drag(qapp, windows):
    run_drag(Drag(), Qt.MoveAction)
    windows["held"] = False
    pump(LET_GO_S * 3)
    assert not windows["cancels"]


# --- the drags of the app ------------------------------------------------------------

def test_every_drag_in_the_app_starts_through_the_guard():
    stray = []
    for path in sorted(SRC.rglob("*.py")):
        if path.name == "drag_guard.py":
            continue
        text = path.read_text(encoding="utf-8")
        for name in sorted(set(re.findall(r"(\w+)\s*=\s*QDrag\(", text))):
            if re.search(rf"\b{name}\.exec\(", text):
                stray.append(f"{path.relative_to(SRC)}: {name}.exec()")
        if "QDrag(" in text and "run_drag(" not in text:
            stray.append(f"{path.relative_to(SRC)}: a QDrag and no run_drag")
        for call in re.findall(r"run_drag\(([^\n]*)\)", text):
            if call.count(",") < 2:             # the drag, the actions, the event
                stray.append(f"{path.relative_to(SRC)}: run_drag({call}) names no event")
    assert not stray


def caught(monkeypatch):
    calls = []

    def fake(drag, actions, event=None):
        calls.append((actions, event))
        drag.deleteLater()
        return Qt.IgnoreAction
    monkeypatch.setattr(param_cards, "run_drag", fake)
    return calls


def test_a_card_hands_the_guard_its_mouse_event(qapp, monkeypatch):
    calls = caught(monkeypatch)
    card = ParamCard({"id": "c1", "param": "Hoodie", "ptype": "Bool", "kind": "toggle",
                      "label": "Hoodie"})
    card.show()
    qapp.processEvents()
    press = QMouseEvent(QEvent.MouseButtonPress, QPointF(60, 12), QPointF(60, 12),
                        Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    card.mousePressEvent(press)
    far = QPointF(60 + QApplication.startDragDistance() * 3, 12)
    move = mouse_move(far)
    card.mouseMoveEvent(move)
    assert calls == [(Qt.MoveAction, move)]
    assert card.isVisible()                 # not started: the card is back
    card.close()


def test_the_parameter_list_hands_the_guard_its_mouse_event(qapp, monkeypatch):
    """A view's startDrag() is handed no event, so the list keeps the move."""
    calls = caught(monkeypatch)
    tree = ParamTree()
    tree.setColumnCount(3)
    item = QTreeWidgetItem(["Hoodie", "Bool", ""])
    item.setData(0, Qt.UserRole, "Hoodie")
    item.setData(1, Qt.UserRole, "Bool")
    tree.addTopLevelItem(item)
    tree.resize(320, 200)
    tree.show()
    qapp.processEvents()
    at = QPointF(tree.visualItemRect(item).center())
    vp = tree.viewport()
    glob = QPointF(vp.mapToGlobal(at.toPoint()))
    QApplication.sendEvent(vp, QMouseEvent(QEvent.MouseButtonPress, at, glob, Qt.LeftButton,
                                           Qt.LeftButton, Qt.NoModifier))
    far = at + QPointF(QApplication.startDragDistance() * 3, 0)
    move = QMouseEvent(QEvent.MouseMove, far, glob + QPointF(far - at), Qt.NoButton,
                       Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(vp, move)
    assert len(calls) == 1
    actions, event = calls[0]
    assert actions == Qt.CopyAction
    assert event is not None and event.deviceType() == QInputDevice.DeviceType.Mouse
    assert tree._move_event is None          # not kept past the move
    tree.close()
