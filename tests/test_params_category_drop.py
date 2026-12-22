"""A whole category dragged onto another lands where its preview shows.

The preview of a category dragged *up* goes in above the one it is dragged
onto and pushes that one out from under the pointer -- so the pointer is on
the preview, which is only a picture. Let go there, the category used to stay
where it was (seen on screen, December 2026). The board takes that drop now.

The drag is delivered the way the platform delivers it: to the window, which
finds the widget under the pointer for each move. A drop sent straight to a
category would never have met the preview."""

import pytest
from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt
from PySide6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent
from PySide6.QtWidgets import QApplication

from test_params_page import page, pump, qapp  # noqa: F401 (fixture)
from ui.views import param_cards
from ui.views.param_cards import MIME_CATEGORY, MIME_CONTROL


def order(host):
    return [cat["id"] for cat in host._params_book.board["categories"]]


@pytest.fixture
def board(qapp):
    """The real page in one column, three categories with a control each."""
    host, ui, root = page(qapp)
    book = host._params_book
    while len(book.board["categories"]) < 3:
        host.params_edit("add_category")
    for cat in book.board["categories"][:3]:
        host.params_edit("add_control", "Hoodie", "toggle", category=cat["id"])
    root.resize(760, 1500)                      # one column: every category under the last
    pump(qapp, 10)
    assert ui._params_ncols == 1
    yield host, ui, root, order(host)[:3]
    QApplication.sendEvent(root.windowHandle(), QDragLeaveEvent())
    param_cards.clear_drag_ghost()
    root.hide()


class Drag:
    """A category picked up by its grip, as ParamCategory does it, and then
    whatever the platform would send to the window."""

    def __init__(self, qapp, ui, root, dragged, kind=MIME_CATEGORY):
        self.qapp, self.ui, self.root = qapp, ui, root
        self.box = ui._params_boxes[dragged]
        self.md = QMimeData()
        self.md.setData(kind, dragged.encode())
        param_cards.register_drag_ghost(self.box.grab())
        self.box.hide()                          # the others close the gap it leaves
        pump(qapp, 10)
        self.entered = False

    def _send(self, cls, at):
        pos = self.root.mapFromGlobal(at)
        ev = (cls(QPointF(pos), Qt.MoveAction, self.md, Qt.LeftButton, Qt.NoModifier)
              if cls is QDropEvent else
              cls(pos, Qt.MoveAction, self.md, Qt.LeftButton, Qt.NoModifier))
        QApplication.sendEvent(self.root.windowHandle(), ev)
        pump(self.qapp)                         # the layout follows a preview
        return ev

    def enter(self, at):
        self.entered = True
        return self._send(QDragEnterEvent, at)

    def move(self, at):
        if not self.entered:
            self.enter(at)
        return self._send(QDragMoveEvent, at)

    def drop(self, at):
        ev = self._send(QDropEvent, at)
        param_cards.clear_drag_ghost()           # what the grip does once the drag is over
        try:
            self.box.show()
            self.box.category_drag_done.emit()
        except RuntimeError:
            pass                                 # the board was rebuilt
        pump(self.qapp, 10)
        return ev


def middle(widget) -> QPoint:
    return widget.mapToGlobal(widget.rect().center())


def under(widget) -> QPoint:
    """In the gap right under a widget: the board's bare ground."""
    return widget.mapToGlobal(QPoint(widget.width() // 2, widget.height() + 4))


def at(root, point):
    return root.childAt(root.mapFromGlobal(point))


def test_dragged_up_the_preview_ends_up_under_the_pointer(qapp, board):
    """What made the drop go nowhere: the preview takes the target's place."""
    host, ui, root, cats = board
    drag = Drag(qapp, ui, root, cats[2])
    target = ui._params_boxes[cats[0]]
    aim = middle(target)
    assert drag.enter(aim).isAccepted()                      # onto the category itself
    preview = ui._params_cat_ghost
    assert preview is not None
    assert at(root, aim) is preview                          # the category has moved away
    assert not target.geometry().contains(ui._params_board.mapFromGlobal(aim))


def test_a_category_dragged_up_and_let_go_on_its_preview_lands_there(qapp, board):
    host, ui, root, cats = board
    drag = Drag(qapp, ui, root, cats[2])
    aim = middle(ui._params_boxes[cats[0]])
    drag.move(aim)
    assert at(root, aim) is ui._params_cat_ghost
    assert drag.move(aim + QPoint(1, 0)).isAccepted()        # the hand never holds still
    assert drag.drop(aim + QPoint(1, 0)).isAccepted()
    assert order(host)[:3] == [cats[2], cats[0], cats[1]]    # before it, as the preview said
    assert ui._params_cat_ghost is None


def test_the_gap_between_the_preview_and_its_category_lands_too(qapp, board):
    host, ui, root, cats = board
    drag = Drag(qapp, ui, root, cats[2])
    drag.move(middle(ui._params_boxes[cats[1]]))
    gap = under(ui._params_cat_ghost)
    assert at(root, gap) is ui._params_board                 # neither the picture nor a category
    assert drag.move(gap).isAccepted()
    assert drag.drop(gap).isAccepted()
    assert order(host)[:3] == [cats[0], cats[2], cats[1]]


def test_dragged_down_it_lands_on_the_category_and_on_the_preview_under_it(qapp, board):
    host, ui, root, cats = board
    drag = Drag(qapp, ui, root, cats[0])
    target = ui._params_boxes[cats[2]]
    aim = middle(target)
    assert drag.move(aim).isAccepted()
    assert at(root, aim) is not ui._params_cat_ghost         # the preview went in below it
    assert target.geometry().contains(ui._params_board.mapFromGlobal(aim))
    assert drag.drop(aim).isAccepted()
    assert order(host)[:3] == [cats[1], cats[2], cats[0]]

    now = order(host)[:3]
    drag = Drag(qapp, ui, root, now[0])
    drag.move(middle(ui._params_boxes[now[1]]))
    on_preview = middle(ui._params_cat_ghost)
    assert at(root, on_preview) is ui._params_cat_ghost
    assert drag.move(on_preview).isAccepted()
    assert drag.drop(on_preview).isAccepted()
    assert order(host)[:3] == [now[1], now[0], now[2]]


def test_in_two_columns_the_preview_in_the_other_column_takes_it_too(qapp, board):
    host, ui, root, cats = board
    root.resize(1900, 1500)
    pump(qapp, 10)
    assert ui._params_ncols == 2                             # cats[1] is alone on the right
    brd = ui._params_board
    drag = Drag(qapp, ui, root, cats[0])
    right = ui._params_boxes[cats[1]]
    assert brd.mapFromGlobal(middle(right)).x() > brd.width() // 2
    drag.move(middle(right))
    on_preview = middle(ui._params_cat_ghost)                # under it, in its column
    assert brd.mapFromGlobal(on_preview).x() > brd.width() // 2
    assert at(root, on_preview) is ui._params_cat_ghost
    beside = QPoint(middle(ui._params_boxes[cats[2]]).x(), under(ui._params_boxes[cats[2]]).y())
    assert at(root, beside) is brd
    assert not drag.move(beside).isAccepted()                # level with nothing of the preview
    assert drag.move(on_preview).isAccepted()
    assert drag.drop(on_preview).isAccepted()
    assert order(host)[:3] == [cats[1], cats[0], cats[2]]


def test_let_go_on_the_board_away_from_the_preview_changes_nothing(qapp, board):
    host, ui, root, cats = board
    drag = Drag(qapp, ui, root, cats[2])
    drag.move(middle(ui._params_boxes[cats[0]]))             # the preview, then cats[0], cats[1]
    assert ui._params_cat_ghost is not None
    away = under(ui._params_boxes[cats[0]])
    assert at(root, away) is ui._params_board
    assert not drag.move(away).isAccepted()                  # the pointer says no
    assert not drag.drop(away).isAccepted()
    assert order(host)[:3] == cats


def test_from_the_bare_board_onto_the_preview_still_lands(qapp, board):
    """The pointer may reach the preview without crossing a category."""
    host, ui, root, cats = board
    drag = Drag(qapp, ui, root, cats[2])
    drag.move(middle(ui._params_boxes[cats[0]]))
    drag.move(root.mapToGlobal(QPoint(2, 2)))                # off the board altogether
    assert not drag.move(under(ui._params_boxes[cats[0]])).isAccepted()
    on_preview = middle(ui._params_cat_ghost)
    assert drag.move(on_preview).isAccepted()
    assert drag.drop(on_preview).isAccepted()
    assert order(host)[:3] == [cats[2], cats[0], cats[1]]


def test_the_board_takes_nothing_without_a_preview(qapp, board):
    host, ui, root, cats = board
    drag = Drag(qapp, ui, root, cats[2])
    bare = under(ui._params_boxes[cats[0]])
    assert at(root, bare) is ui._params_board
    assert not drag.enter(bare).isAccepted()
    assert not drag.move(bare).isAccepted()
    assert not drag.drop(bare).isAccepted()
    assert order(host)[:3] == cats


def test_only_the_category_the_preview_is_of_lands_on_it(qapp, board):
    """A control dragged over a leftover preview is none of the board's business."""
    host, ui, root, cats = board
    drag = Drag(qapp, ui, root, cats[2])
    drag.move(middle(ui._params_boxes[cats[0]]))
    on_preview = middle(ui._params_cat_ghost)
    for kind, what in ((MIME_CONTROL, "k1"), (MIME_CATEGORY, cats[1])):
        other = QMimeData()
        other.setData(kind, what.encode())
        drag.md = other
        QApplication.sendEvent(root.windowHandle(), QDragLeaveEvent())
        assert not drag.enter(on_preview).isAccepted()
        assert not drag.move(on_preview).isAccepted()
        assert not drag._send(QDropEvent, on_preview).isAccepted()
    assert order(host)[:3] == cats


def test_the_preview_going_takes_its_landing_place_with_it(qapp, board):
    host, ui, root, cats = board
    drag = Drag(qapp, ui, root, cats[2])
    first = ui._params_boxes[cats[0]]
    drag.move(middle(first))
    assert drag.move(under(ui._params_cat_ghost)).isAccepted()
    ui._params_clear_cat_ghost()                             # as when the drag is over
    pump(qapp, 10)
    assert not drag.move(under(first)).isAccepted()          # bare board again
    drag.move(middle(first))                                 # shown again ...
    assert ui._params_cat_ghost is not None
    ui._params_rebuild()                                     # ... and the board rebuilt under it
    pump(qapp, 10)
    assert ui._params_cat_ghost is None
    QApplication.sendEvent(root.windowHandle(), QDragLeaveEvent())
    drag.entered = False
    assert not drag.move(under(ui._params_boxes[cats[0]])).isAccepted()
    assert order(host)[:3] == cats
