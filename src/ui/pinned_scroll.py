"""A page's scroll area with a bar pinned above what scrolls.

The bar sits in the scroll area's top margin, so the page scrolls under it
and it never scrolls away: the Coyote page's Beta bar with its big Stop
(Blise's ask, 2026-12-21: a beta to test carefully, with a big stop button
at the top). The area is still a QScrollArea -- its scroll bar, widget()
and ensureWidgetVisible work as on every other page.
"""

from typing import Optional

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QScrollArea, QWidget


class PinnedScrollArea(QScrollArea):

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._top: Optional[QWidget] = None

    def pinned_top(self) -> Optional[QWidget]:
        return self._top

    def pin_top(self, bar: QWidget) -> None:
        """Pins `bar` above the scrolling page. It keeps its own height
        (for its width) and spans the page, up to the scroll bar."""
        self._top = bar
        bar.setParent(self)
        bar.installEventFilter(self)
        self.viewport().installEventFilter(self)
        bar.show()
        bar.raise_()
        self._place_top()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_top()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        # the bar's text changed (LayoutRequest), or the scroll bar came or
        # went and the page got narrower or wider (the viewport's Resize)
        if self._top is not None and (
                (watched is self._top and event.type() == QEvent.LayoutRequest)
                or (watched is self.viewport() and event.type() == QEvent.Resize)):
            self._place_top()
        return super().eventFilter(watched, event)

    def _place_top(self) -> None:
        bar = self._top
        if bar is None:
            return
        width = self.viewport().geometry().right() + 1
        if width <= 0:
            width = self.width()
        height = bar.sizeHint().height()
        if bar.hasHeightForWidth():
            height = max(height, bar.heightForWidth(width))
        height = max(height, bar.minimumSizeHint().height())
        margins = self.viewportMargins()
        if margins.top() != height:
            self.setViewportMargins(margins.left(), height, margins.right(), margins.bottom())
            width = self.viewport().geometry().right() + 1
        bar.setGeometry(0, 0, max(0, width), height)
