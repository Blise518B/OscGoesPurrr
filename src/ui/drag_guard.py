"""A drag ends when the mouse button comes up -- also when Qt misses it.

On Windows Qt hands a drag to the system's own loop and turns the dragged
picture into the mouse pointer. It leaves that loop once it has seen a
button held and then sees it let go (QWindowsOleDropSource::QueryContinueDrag,
the same in Qt's newest code). A button let go in the instant the drag
starts -- a click that slips, a flick -- is never seen held, so the drag runs
on with nothing held: the picture stays on the pointer, the dragged card
stays hidden, and the next click drops it wherever that is instead of
clicking. A friend's report; on screen it took one flick, and the click
after it removed a control from the Avatar Remote (December 2026).

So every drag in the app starts through `run_drag`:

* A drag a mouse asks for with no button held any more is not started.
* While one runs, a timer reads the buttons the way Qt does. None held on
  two looks at least `LET_GO_S` apart is a release Qt missed, and the drag
  is cancelled: nothing is dropped, the card is back where it was. Never on
  the first look -- for one look an ordinary drop reads the same, and
  cancelling there would turn drops into nothing.

Touch and pen start with no mouse button held: Qt presses it for them once
the drag has begun. So theirs are always started. Running, they are watched
like the rest, because Qt ends them on that same button.

The timer turns only while Windows' drag loop does. Over a window that takes
drops -- all of OGP's -- the loop keeps turning with the mouse still: on
screen a flicked card, list row or category was back a quarter of a second
after its drag began, the mouse not moving, and the click after it clicked.
Over anything else the loop waits for the mouse, so there a stuck drag goes
once the mouse has moved for `LET_GO_S`.

Anywhere but Windows a drag is Qt's own loop, and this is `drag.exec()`.
"""

import sys
import time
from typing import Optional

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QDrag, QInputDevice

LOOK_MS = 40            # how often a running drag is looked at
LET_GO_S = 0.15         # nothing held for this long: Qt missed the release

_WINDOWS = sys.platform == "win32"
_MOUSE = (QInputDevice.DeviceType.Mouse, QInputDevice.DeviceType.TouchPad)
_BUTTONS = (0x01, 0x02, 0x04, 0x05, 0x06)    # VK_LBUTTON, R, M, XBUTTON1, XBUTTON2
_CURSOR_SHOWING = 0x1

if _WINDOWS:
    import ctypes
    from ctypes import wintypes

    class _CursorInfo(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("hCursor", wintypes.HANDLE), ("ptScreenPos", wintypes.POINT)]

    # a private handle, so these signatures don't leak into other modules
    _user32 = ctypes.WinDLL("user32")
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _user32.GetCursorInfo.argtypes = [ctypes.POINTER(_CursorInfo)]
    _user32.GetCursorInfo.restype = wintypes.BOOL


def _button_held() -> bool:
    """Any mouse button, read as Qt's drag loop reads them -- the button
    itself, not the messages still waiting about it."""
    return any(_user32.GetAsyncKeyState(key) < 0 for key in _BUTTONS)


def _pointer_shown() -> bool:
    """False while Windows has put the mouse pointer away for touch or pen."""
    info = _CursorInfo()
    info.cbSize = ctypes.sizeof(_CursorInfo)
    return bool(_user32.GetCursorInfo(ctypes.byref(info))
                and info.flags & _CURSOR_SHOWING)


def _asked_by_mouse(event) -> bool:
    """Is `event`, the one that started the drag, a mouse's? A finger and a
    pen reach widgets as mouse events too, but with their own device -- and
    when in doubt it is not a mouse, so the drag starts as it always did."""
    if event is None:
        return False
    try:
        return event.deviceType() in _MOUSE and _pointer_shown()
    except (AttributeError, RuntimeError):
        return False


def _cancel() -> None:
    QDrag.cancel()


class LetGo:
    """Has a running drag been without a button for long enough?"""

    def __init__(self) -> None:
        self._since: Optional[float] = None

    def look(self, held: bool, now: float) -> bool:
        """One look at the buttons; True when the drag is to be cancelled."""
        if held:
            self._since = None
            return False
        if self._since is None:
            self._since = now               # may still be an ordinary drop
            return False
        return now - self._since >= LET_GO_S


class _Watch(QObject):
    """Looks at a running drag every `LOOK_MS`. Its timer runs inside
    Windows' drag loop too: Qt handles events each time the loop asks it
    whether to go on."""

    def __init__(self) -> None:
        super().__init__()
        self._let_go = LetGo()
        self._timer = self.startTimer(LOOK_MS)

    def timerEvent(self, event) -> None:  # noqa: N802
        if self._let_go.look(_button_held(), time.monotonic()):
            _cancel()

    def stop(self) -> None:
        self.killTimer(self._timer)


def run_drag(drag: QDrag, actions, event=None) -> Qt.DropAction:
    """`drag.exec(actions)`, guarded. `event` is the mouse event that asked
    for the drag, where there is one. Returns what the drop did --
    `Qt.IgnoreAction` for a drag that was not started or was cancelled."""
    if not _WINDOWS:
        return drag.exec(actions)
    if _asked_by_mouse(event) and not _button_held():
        drag.deleteLater()                  # Qt only clears away a drag it ran
        return Qt.IgnoreAction
    watch = _Watch()
    try:
        return drag.exec(actions)
    finally:
        watch.stop()
