"""Draw the OGP VRChat group's banner, nameplate banner, icon and gallery
into docs/vrchat-group/.

  banner.png     2000 x 1125, the group's banner (vrchat.com -> the group ->
                 Banner; VRC+ needed to change it)
  nameplate.png  2048 x 385, the Group Nameplate Banner, for the separate
                 nameplate-only upload, in its Anchored mode (see below)
  icon.png       1024 x 1024, the group's icon; VRChat shows it as a circle
  gallery-<n>-<page>.png
                 1920 x 1080, for the group's gallery: the real app,
                 rendered headless on demo data (tools/app_shots.py) --
                 first every page fanned out under the slogan, then a page
                 a card with its steps (ui/page_steps.py) ringed and
                 pointed at

VRChat shows the one 16:9 banner in many crops, and the new nameplates
(open beta 1878, July 2026) moved all of them. VRChat's template for it,
"GroupBannerTemplate 16x9" -- a draft on feedback post 1878 on 2026-08-06,
"the live template" since the developer update of 2026-09-10 -- is measured
below, next to the live client's, measured in game by the community tool
the VRChat wiki links (tokage-lab.com's Group Banner Creator). The guides
from 2023 are for the old nameplates. On the 2000 x 1125 canvas:

  nameplate, menu closed   VRChat's "always visible" dome, x 475-1523,
                           y 327-551; a long name can crop its top to 408
  nameplate, menu open     x 321-1677, y 327-551
  nameplate, long name     the August draft's "sometimes": the full width,
                           y 322-790, but never the arch behind the plate
                           (x 496-1502, y 553-790); the live template calls
                           everything outside the plate bleed
  group page in game       the full width, y 394-731, dimmed to 75 %
  compact card in game     the full width, y 158 down
  website                  the whole image (the group list at 256 x 144);
                           an event without a picture shows it cropped
                           to fit, the bottom third under its title bar

So the name sits where every nameplate shows it (inside the dome, below
408 and above the live client's 534), the tagline and the things OGP
drives under it, where only the group pages show them, and the icon above,
which only the website and the compact card show.

The nameplate's own image (developer update of 2026-11-19: the slot is
"almost here"; a group without one keeps the banner's crops above) has two
modes. Centered crops it like the banner's dome. Anchored pins its
bottom-left corner to the plate's and never scales it, so a longer plate
shows more of it, to the right and above -- the same on every nameplate.
Its template, 2048 x 385, measured:

  always visible           x 0-686, y 85-230, both top corners rounded
  plate expanded           x 0-1388, y 0-230
  long names               the rest of y 0-230 (x 1388-2048)
  bleed                    below 230: "avoid important elements"

So the icon and the name fill the always-visible corner, the tagline sits
beside them where an expanded plate shows it, and the things OGP drives
follow as icons, which only long names show. When VRChat moves a zone,
change it here and re-run.

Uploads must be under 10 MB and are scaled down above 2048 px.

Run from the project root:
    venv\\Scripts\\python.exe tools\\make_vrc_group_images.py [--sheet out.png]

--sheet also draws the banner with every zone outlined and each crop the
way VRChat shows it, to check a change against.
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from pathlib import Path

# the stock 518 green in Neon, not whatever this PC's OGP is set to
os.environ["OGP_UI_ACCENT"] = "default"
os.environ["OGP_UI_MODE"] = "neon"
os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import make_app_icon as icon  # noqa: E402  (sets the offscreen platform)
import make_menu_icons  # noqa: E402,F401  (points offscreen Qt at the system fonts)
import make_site_images as site  # noqa: E402

from PIL import Image, ImageDraw, ImageFilter  # noqa: E402
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt  # noqa: E402
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QImage,  # noqa: E402
                           QPainter, QPainterPath, QPainterPathStroker, QPen,
                           QRadialGradient)

from PySide6.QtWidgets import QApplication  # noqa: E402

import app_shots  # noqa: E402
from ui import icons as ui_icons  # noqa: E402
from ui import page_steps  # noqa: E402
from version import VERSION  # noqa: E402

T = icon.T
OUT = icon.REPO / "docs" / "vrchat-group"
W, H = 2000, 1125
ICON = 1024
URL = "blise518b.github.io/OscGoesPurrr"
FACTS = "Free & open source  ·  Windows & Linux  ·  " + URL
# what OGP drives, each with its one icon (ui.icons) -- the banner's chips
# (PSVR2 left out: six don't fit under the name at a readable size)
CHIPS = (("toys", "Toys"), ("shock", "Shockers"), ("suits", "Suits"),
         ("friends", "Friends"), ("params", "Avatar Remote"))

# VRChat's live template, measured from its image: (x0, y0, x1, y1, rx, ry),
# a box whose top corners are quarter ellipses.
DOME = (475, 327, 1523, 551, 240, 224)        # nameplate, menu closed
EXPANDED = (321, 327, 1677, 551, 48, 48)      # nameplate, menu open
LONG_NAME_Y = 408                             # a long name can crop the dome to here
# The August draft's (the live template has only bleed outside the plate)
BAND = (0, 322, W, 790)                       # nameplate, "sometimes shown"
ARCH = (496, 553, 1502, 790, 264, 237)        # behind the plate: never shown
# The live client, measured in game.
LIVE_SHORT = (324, 317, 1672, 534, 240, 240)  # nameplate, short name
LIVE_BOTTOM = 534                             # the plate covers everything below
GROUP_PAGE = (394, 731)                       # in-game group page, dimmed
GROUP_PAGE_DIM = 0.75
COMPACT_TOP = 158                             # in-game compact card
LIST_THUMB = (256, 144)                       # the website's group list

# The nameplate's own image, Anchored mode: its template, measured
NW, NH = 2048, 385
NP_ALWAYS = (0, 85, 686, 230, 146, 145)       # always visible
NP_EXPANDED = (0, 0, 1388, 230, 49, 49)       # while the plate is expanded
NP_BOTTOM = 230                               # bleed below: never shown
# everything OGP drives, as icons, where only long names show them
NP_THINGS = ("toys", "shock", "suits", "psvr2", "friends", "params")

GW, GH = 1920, 1080
SHOT = (1240, 880)       # the app window as rendered (880 high: the sidebar fits
                         # without a scrollbar, Toys and Log included) ...
SHOT_SCALE = 0.84        # ... and how big a page's card shows it, at most --
FOOT_GAP = 14            # less if it would come closer than this to the footer
BAR = 40                 # the title bar drawn over it
RADIUS = 14              # the window's corners
COLUMN_X = 110           # the text column's left edge, and the footer's
# The gallery after the overview, a card a page: (file, page, art, kicker,
# headline, what to do on the page first -- "open a chain", or a feature
# switch the demo keeps off, on for this card only). The arrows are the
# page's steps in ui/page_steps.py.
SHOTS = (
    ("toys", "Toys", "toys", "TOYS", "Your avatar's touches, on your toys.", "open a chain"),
    ("friends", "Friends", "friends", "FRIENDS", "Hand your friends the remote.", None),
    ("shockers", "Shockers", "shock", "SHOCKERS", "PiShock and OpenShock, straight over USB.", None),
    ("suits", "Suits", "suits", "SUITS",
     "bHaptics, OWO and haptic trackers feel the same touch.", None),
    ("psvr2", "PSVR2", "psvr2", "PSVR2", "Your PSVR2 headset rumbles with it.", "feature_psvr2"),
    ("avatar-remote", "Avatar Remote", "params", "AVATAR REMOTE",
     "Your avatar's toggles, on one board.", None),
)
# The overview's fan of windows, drawn back to front: (page, degrees, scale,
# centre x as a share of the width, centre y)
FAN = (
    ("Suits", -7.0, 0.46, 0.17, 640),
    ("Avatar Remote", 7.0, 0.46, 0.83, 640),
    ("Friends", -3.5, 0.57, 0.31, 625),
    ("Shockers", 3.5, 0.57, 0.69, 625),
    ("Home", 0.0, 0.70, 0.50, 615),
)
# The overview's chips: everything OGP drives, each in its one icon
FAN_CHIPS = (("toys", "Toys"), ("shock", "Shockers"), ("suits", "Suits"),
             ("psvr2", "PSVR2"), ("friends", "Friends"), ("params", "Avatar Remote"))


def top_rounded(x0, y0, x1, y1, rx, ry) -> QPainterPath:
    """A box whose top corners are quarter ellipses -- every nameplate
    zone's shape. A corner taller than the box is cut off at its bottom."""
    bottom = max(y1, y0 + ry)
    p = QPainterPath(QPointF(x0, bottom))
    p.lineTo(x0, y0 + ry)
    p.arcTo(QRectF(x0, y0, 2 * rx, 2 * ry), 180, -90)
    p.lineTo(x1 - rx, y0)
    p.arcTo(QRectF(x1 - 2 * rx, y0, 2 * rx, 2 * ry), 90, -90)
    p.lineTo(x1, bottom)
    p.closeSubpath()
    box = QPainterPath()
    box.addRect(QRectF(x0, y0, x1 - x0, y1 - y0))
    return p.intersected(box)


def name_zone() -> QPainterPath:
    """Where every nameplate shows the banner: the draft's dome below the
    long-name line, inside the live client's short-name strip."""
    rows = QPainterPath()
    rows.addRect(QRectF(0, LONG_NAME_Y, W, LIVE_BOTTOM - LONG_NAME_Y))
    return top_rounded(*DOME).intersected(top_rounded(*LIVE_SHORT)).intersected(rows)


def under_zone() -> QPainterPath:
    """Under the name, where only the group pages show the banner: behind
    the plate (so no long name's nameplate peeks at it) and above the
    group page's bottom edge."""
    rows = QPainterPath()
    rows.addRect(QRectF(0, 0, W, GROUP_PAGE[1]))
    return top_rounded(*ARCH).intersected(rows)


def _text(family: str, px: int, text: str, spacing: float = 0) -> QPainterPath:
    f = QFont(family)
    f.setPixelSize(px)
    if spacing:
        f.setLetterSpacing(QFont.AbsoluteSpacing, spacing)
    p = QPainterPath()
    p.addText(0, 0, f, text)
    return p


def _wordmark(family: str, px: int) -> QPainterPath:
    return _text(family, px, "OscGoesPurrr", px * 2 / 76)  # the og-card's spacing


def _fits(path: QPainterPath, zone: QPainterPath, margin: float) -> bool:
    return zone.contains(path.boundingRect().adjusted(-margin, -margin, margin, margin))


def fitted_wordmark(family: str, zone: QPainterPath, margin: float = 22) -> QPainterPath:
    """The largest "OscGoesPurrr" that fits inside `zone` with `margin` to
    spare, centred across it and as near its middle row as it fits."""
    zr = zone.boundingRect()
    best = None
    for px in range(60, 240, 2):
        p = _wordmark(family, px)
        br = p.boundingRect()
        fits = []
        for dy in range(-60, 61, 2):
            q = p.translated(zr.center().x() - br.center().x(),
                             zr.center().y() + dy - br.center().y())
            if _fits(q, zone, margin):
                fits.append((abs(dy), q))
        if not fits:
            break
        best = min(fits, key=lambda f: f[0])[1]
    if best is None:
        raise SystemExit("the name does not fit the nameplate zone at any size")
    return best


def fitted_line(family: str, text: str, top: float, zone: QPainterPath, largest: int,
                margin: float = 16) -> QPainterPath:
    """`text` centred with its top at `top`, at the largest size up to
    `largest` px that keeps it inside `zone`."""
    for px in range(largest, 19, -1):
        p = _text(family, px, text)
        br = p.boundingRect()
        p = p.translated(W / 2 - br.center().x(), top - br.top())
        if _fits(p, zone, margin):
            return p
    raise SystemExit(f"{text!r} does not fit under the name at any size")


def _qimage(width: int, height: int, fill=Qt.transparent) -> QImage:
    img = QImage(width, height, QImage.Format_ARGB32)
    img.fill(fill)
    return img


def _pil(img: QImage) -> Image.Image:
    raw = bytes(img.constBits())
    # Format_ARGB32 is BGRA in memory on little-endian machines.
    return Image.frombuffer("RGBA", (img.width(), img.height()), raw,
                            "raw", "BGRA", 0, 1).copy()


def _painter(img: QImage) -> QPainter:
    g = QPainter(img)
    g.setRenderHint(QPainter.Antialiasing, True)
    g.setRenderHint(QPainter.TextAntialiasing, True)
    return g


def _glow(g: QPainter, cx: float, cy: float, rx: float, ry: float, alpha: int) -> None:
    """A soft ellipse of the dark green tint, fading out to its edge."""
    g.save()
    g.translate(cx, cy)
    g.scale(1.0, ry / rx)
    grad = QRadialGradient(QPointF(0, 0), rx)
    tint = QColor(T.NEON["tint"])
    tint.setAlpha(alpha)
    clear = QColor(tint)
    clear.setAlpha(0)
    grad.setColorAt(0.0, tint)
    grad.setColorAt(1.0, clear)
    g.setPen(Qt.NoPen)
    g.setBrush(grad)
    g.drawEllipse(QPointF(0, 0), rx, rx)
    g.restore()


def _blurred(img: Image.Image, radius: float, alpha: float) -> Image.Image:
    out = img.filter(ImageFilter.GaussianBlur(radius))
    a = out.getchannel("A").point(lambda v: int(v * alpha))
    out.putalpha(a)
    return out


def _chip_width(label: str, font: QFont, height: float) -> float:
    return height * (0.42 + 0.56 + 0.2 + 0.42) + QFontMetricsF(font).horizontalAdvance(label)


def _chip(g: QPainter, x: float, y: float, what: str, label: str, font: QFont,
          height: float) -> None:
    """One chip, the header-chip pattern: --card pill, --line border, the
    thing's icon in its colour."""
    g.setFont(font)
    size = height * 0.56
    pad, gap = height * 0.42, height * 0.2
    width = _chip_width(label, font, height)
    g.setPen(QPen(QColor(T.NEON["line"]), 2))
    g.setBrush(QColor(T.NEON["card"]))
    g.drawRoundedRect(QRectF(x, y, width, height), height / 2, height / 2)
    g.save()
    g.translate(x + pad, y + (height - size) / 2)
    g.scale(size / 20.0, size / 20.0)
    draw, colour = _feature_art(what)
    draw(g, QColor(colour))
    g.restore()
    g.setPen(QColor(T.NEON["txt"]))
    g.drawText(QRectF(x + pad + size + gap, y, width, height), Qt.AlignLeft | Qt.AlignVCenter, label)


def _ground(width: int, height: int, cx: float, cy: float, rx: float, ry: float) -> QImage:
    """Every image's ground: Neon bg, a faint dot grid, the tint glowing
    around (cx, cy)."""
    base = _qimage(width, height, QColor(T.NEON["bg"]))
    g = _painter(base)
    dot = QColor(T.NEON["line"])
    dot.setAlpha(34)
    g.setPen(Qt.NoPen)
    g.setBrush(dot)
    for y in range(20, height, 40):
        for x in range(20, width, 40):
            g.drawEllipse(QPointF(x, y), 1.6, 1.6)
    _glow(g, cx, cy, rx, ry, 235)
    g.end()
    return base


def draw_banner(title: str, body: str) -> Image.Image:
    base = _ground(W, H, W / 2, 470, 1150, 330)   # glowing behind the name
    name = fitted_wordmark(title, name_zone())
    lit = _qimage(W, H)
    g = _painter(lit)
    g.fillPath(name, QColor(T.NEON["accent"]))
    g.end()
    glow = _blurred(_pil(lit), 22, 0.45)

    top = _qimage(W, H)
    g = _painter(top)
    g.fillPath(name, QColor(T.NEON["accent"]))

    under = under_zone()
    g.fillPath(fitted_line(body, site.TAGLINE, 584, under, 50), QColor(T.NEON["txt"]))

    # the chips as large as fit under the tagline, their row's middle at 683
    f = QFont(body)
    for px in range(32, 21, -1):
        f.setPixelSize(px)
        chip_h, chip_gap = round(px * 1.94), round(px * 0.65)
        chip_y = 683 - chip_h / 2
        widths = [_chip_width(label, f, chip_h) for _, label in CHIPS]
        row = sum(widths) + chip_gap * (len(widths) - 1)
        if under.contains(QRectF((W - row) / 2 - 12, chip_y - 12, row + 24, chip_h + 24)):
            break
    else:
        raise SystemExit("the chips do not fit under the name")
    x = (W - row) / 2
    for (what, label), width in zip(CHIPS, widths):
        _chip(g, x, chip_y, what, label, f, chip_h)
        x += width + chip_gap

    f.setPixelSize(30)
    g.setFont(f)
    g.setPen(QColor(T.NEON["muted"]))
    g.drawText(QRectF(0, 812, W, 50), Qt.AlignCenter, FACTS)
    g.end()

    out = _pil(base)
    out.alpha_composite(glow)
    out.alpha_composite(_pil(top))
    # above every nameplate (the highest starts at 314), clear of the card's top
    mark = icon.render(130, title)
    out.alpha_composite(mark, ((W - mark.width) // 2, 174))
    return out.convert("RGB")


def _np_lockup(family: str, zone: QPainterPath, margin: float = 16):
    """The icon and "OscGoesPurrr" side by side, the largest that fits
    `zone` with `margin` to spare (in the footer's proportions), centred
    across it and as near its middle row as it fits: (icon size, icon's
    top-left, the wordmark's path in place)."""
    zr = zone.boundingRect()
    best = None
    for px in range(40, 200, 2):
        word = _wordmark(family, px)
        br = word.boundingRect()
        size = round(px * 1.53)
        gap = px * 0.37
        total = size + gap + br.width()
        x = zr.center().x() - total / 2
        fits = []
        for dy in range(-50, 51):
            cy = zr.center().y() + dy
            mark = QRectF(x, cy - size / 2, size, size)
            w = word.translated(x + size + gap - br.left(), cy - br.center().y())
            if (zone.contains(mark.adjusted(-margin, -margin, margin, margin))
                    and _fits(w, zone, margin)):
                fits.append((abs(dy), size, mark.topLeft(), w))
        if not fits:
            break
        best = min(fits, key=lambda f: f[0])[1:]
    if best is None:
        raise SystemExit("the name does not fit the nameplate's always-visible corner")
    return best


def draw_nameplate(title: str, body: str) -> Image.Image:
    """The nameplate's own image, for its Anchored mode: OGP's icon and
    name in the corner every plate shows, the tagline beside them for an
    expanded plate, everything OGP drives as icons for long names."""
    always = top_rounded(*NP_ALWAYS)
    size, at, name = _np_lockup(title, always)
    cy = at.y() + size / 2
    base = _qimage(NW, NH, QColor(T.NEON["bg"]))
    g = _painter(base)
    dot = QColor(T.NEON["line"])
    dot.setAlpha(34)
    g.setPen(Qt.NoPen)
    g.setBrush(dot)
    for y in range(20, NH, 40):
        for x in range(20, NW, 40):
            g.drawEllipse(QPointF(x, y), 1.6, 1.6)
    _glow(g, always.boundingRect().center().x() + 60, cy, 900, 200, 235)
    g.end()

    lit = _qimage(NW, NH)
    g = _painter(lit)
    g.fillPath(name, QColor(T.NEON["accent"]))
    g.end()
    glow = _blurred(_pil(lit), 14, 0.45)

    top = _qimage(NW, NH)
    g = _painter(top)
    g.fillPath(name, QColor(T.NEON["accent"]))
    # the tagline in the expanded plate, on the name's middle row
    left = NP_ALWAYS[2] + 48
    room = NP_EXPANDED[2] - 40 - left
    f = QFont(body)
    for px in range(50, 23, -1):
        f.setPixelSize(px)
        if QFontMetricsF(f).horizontalAdvance(site.TAGLINE) <= room:
            break
    g.setFont(f)
    g.setPen(QColor(T.NEON["txt"]))
    g.drawText(QRectF(left, cy - 40, room, 80), Qt.AlignLeft | Qt.AlignVCenter, site.TAGLINE)
    # what OGP drives, each in its one icon and colour, past the expanded plate
    icon_px, step = 52, 100
    x = NP_EXPANDED[2] + (NW - NP_EXPANDED[2] - step * (len(NP_THINGS) - 1) - icon_px) / 2
    for what in NP_THINGS:
        draw, colour = _feature_art(what)
        g.save()
        g.translate(x, cy - icon_px / 2)
        g.scale(icon_px / 20.0, icon_px / 20.0)
        draw(g, QColor(colour))
        g.restore()
        x += step
    g.end()

    out = _pil(base)
    out.alpha_composite(glow)
    out.alpha_composite(_pil(top))
    out.alpha_composite(icon.render(size, title), (round(at.x()), round(at.y())))
    return out.convert("RGB")


def _reach(size: int) -> float:
    """How far the app icon drawn at `size` reaches from its centre,
    its stroke included."""
    w = icon._stroke_width(size)
    box, radius, ears = icon._geometry(size, w)
    s = QPainterPathStroker()
    s.setWidth(w)
    s.setJoinStyle(Qt.RoundJoin)
    s.setCapStyle(Qt.RoundCap)
    shape = s.createStroke(icon._outline(box, radius, ears))
    c = size / 2
    return max(math.hypot(p.x() - c, p.y() - c) for p in shape.toFillPolygon())


def draw_icon(title: str) -> Image.Image:
    """The app icon on the Neon ground, as large as fits VRChat's circle
    with its ear tips well inside the edge."""
    limit = 0.84 * ICON / 2
    size = int(ICON * limit / _reach(ICON))
    while _reach(size) > limit:
        size -= 2
    ground = _qimage(ICON, ICON, QColor(T.NEON["bg"]))
    g = _painter(ground)
    _glow(g, ICON / 2, ICON / 2, ICON * 0.5, ICON * 0.5, 200)
    g.end()
    out = _pil(ground)
    out.alpha_composite(icon.render(size, title), ((ICON - size) // 2, (ICON - size) // 2))
    return out.convert("RGB")


# ---------------------------------------------------------------------------
# The gallery: the real app, a page a card
# ---------------------------------------------------------------------------

def _feature_art(key: str):
    """(draw, colour) for one of the things OGP drives: the app's own icon
    (ui.icons), in the same colour as everywhere else."""
    return ui_icons._IDENTITY_DRAW[key], ui_icons.identity_color(key)


_WRAP = Qt.TextWordWrap | Qt.AlignLeft | Qt.AlignTop


def _wrapped(g: QPainter, x: float, y: float, width: float, text: str, paint: bool) -> float:
    """`text` word-wrapped at most `width` wide, its lines balanced (the
    narrowest width that needs no more lines, so no word is left on a line
    of its own); draws it when `paint`, returns its height either way."""
    def height(w):
        return g.boundingRect(QRectF(x, y, w, 2000), _WRAP, text).height()

    full = height(width)
    lo, hi = width * 0.4, width
    while hi - lo > 2:
        if height((lo + hi) / 2) > full:
            lo = (lo + hi) / 2
        else:
            hi = (lo + hi) / 2
    if paint:
        g.drawText(QRectF(x, y, hi, full), _WRAP, text)
    return full


def _window(shot: Image.Image, title: str, body: str) -> Image.Image:
    """The app window as it sits on the desktop: OGP's title bar over the
    page, rounded corners, the line colour round it."""
    w, h = shot.size
    img = _qimage(w, h + BAR, QColor(T.NEON["panel"]))
    g = _painter(img)
    g.drawImage(QPointF(14, (BAR - 22) / 2), site._qimage(icon.render(22, title)))
    f = QFont(body)
    f.setPixelSize(15)
    g.setFont(f)
    g.setPen(QColor(T.NEON["muted"]))
    g.drawText(QRectF(46, 0, w, BAR), Qt.AlignLeft | Qt.AlignVCenter, f"OscGoesPurrr v{VERSION}")
    g.setPen(QPen(QColor(T.NEON["muted"]), 1.4))
    cy = BAR / 2
    g.drawLine(QPointF(w - 134, cy), QPointF(w - 122, cy))                 # minimise
    g.drawRect(QRectF(w - 88.5, cy - 5.5, 11, 11))                         # maximise
    g.drawLine(QPointF(w - 42, cy - 6), QPointF(w - 30, cy + 6))           # close
    g.drawLine(QPointF(w - 42, cy + 6), QPointF(w - 30, cy - 6))
    g.drawImage(QPointF(0, BAR), site._qimage(shot))
    g.setPen(QPen(QColor(T.NEON["line"]), 2))
    g.setBrush(Qt.NoBrush)
    g.drawRoundedRect(QRectF(1, 1, w - 2, h + BAR - 2), RADIUS, RADIUS)
    g.end()
    out = _pil(img)
    mask = Image.new("L", (out.width * 2, out.height * 2), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1),
                                           RADIUS * 2, fill=255)
    out.putalpha(mask.resize(out.size, Image.LANCZOS))
    return out


def _lifted(canvas: Image.Image, win: Image.Image, x: int, y: int, glow: str,
            glow_alpha: float = 0.3) -> None:
    """`win` onto `canvas` at (x, y), lifted off the ground: a soft shadow
    under it and a glow of `glow` round it."""
    alpha = win.getchannel("A")
    shade = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    shade.paste(Image.new("RGBA", win.size, (0, 0, 0, 255)), (x, y + 28), alpha)
    lit = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    lit.paste(Image.new("RGBA", win.size, QColor(glow).getRgb()), (x, y), alpha)
    canvas.alpha_composite(_blurred(shade, 34, 0.8))
    canvas.alpha_composite(_blurred(lit, 46, glow_alpha))
    layer = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    layer.paste(win, (x, y), win)
    canvas.alpha_composite(layer)


def _footer(canvas: Image.Image, title: str, body: str, slogan: bool = True) -> None:
    """OGP's name and the slogan along the bottom, the site on the right --
    the same on every card (the slogan left out where it is the headline)."""
    top = _qimage(GW, GH)
    g = _painter(top)
    f = QFont(title)
    f.setPixelSize(38)
    f.setLetterSpacing(QFont.AbsoluteSpacing, 1)
    g.setFont(f)
    g.setPen(QColor(T.NEON["accent"]))
    x = COLUMN_X + 72
    g.drawText(QRectF(x, GH - 122, 600, 60), Qt.AlignLeft | Qt.AlignVCenter, "OscGoesPurrr")
    after = x + QFontMetricsF(f).horizontalAdvance("OscGoesPurrr") + 30
    f = QFont(body)
    f.setPixelSize(28)
    g.setFont(f)
    g.setPen(QColor(T.NEON["txt"]))
    if slogan:
        g.drawText(QRectF(after, GH - 122, 700, 60), Qt.AlignLeft | Qt.AlignVCenter, site.TAGLINE)
    g.setPen(QColor(T.NEON["muted"]))
    g.drawText(QRectF(GW - COLUMN_X - 800, GH - 122, 800, 60),
               Qt.AlignRight | Qt.AlignVCenter, URL)
    g.end()
    canvas.alpha_composite(_pil(top))
    canvas.alpha_composite(icon.render(58, title), (COLUMN_X, GH - 122))


def _arrow(g: QPainter, start: QPointF, end: QPointF, colour: QColor,
           from_above: bool = False) -> None:
    """A curved arrow from a step's words to its control, on a dark edge so
    it reads over the screenshot -- arriving level, or `from_above`, down
    onto the control's top."""
    dx = end.x() - start.x()
    c1 = QPointF(start.x() + dx * 0.5, start.y())
    if from_above:
        c2 = QPointF(end.x(), end.y() - max(60.0, abs(end.y() - start.y()) * 1.5))
    else:
        c2 = QPointF(end.x() - dx * 0.5, end.y())
    shaft = QPainterPath(start)
    shaft.cubicTo(c1, c2, end)
    edge = QColor(T.NEON["bg"])
    edge.setAlpha(230)
    head = QPainterPath(end)
    angle = math.atan2(end.y() - c2.y(), end.x() - c2.x())
    for side in (-0.42, 0.42):
        head.lineTo(end.x() - 20 * math.cos(angle + side), end.y() - 20 * math.sin(angle + side))
    head.closeSubpath()
    for pen_colour, width in ((edge, 7.5), (colour, 3.5)):
        g.setPen(QPen(pen_colour, width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
        g.setBrush(Qt.NoBrush)
        g.drawPath(shaft)
        g.setBrush(pen_colour)
        g.drawPath(head)


def _badge(g: QPainter, centre: QPointF, radius: float, n: int, colour: QColor) -> None:
    g.setPen(QPen(QColor(T.NEON["bg"]), 3))
    g.setBrush(colour)
    g.drawEllipse(centre, radius, radius)
    f = QFont(g.font())
    f.setPixelSize(round(radius * 1.15))
    f.setBold(True)
    g.setFont(f)
    g.setPen(QColor(T.NEON["bg"]))
    g.drawText(QRectF(centre.x() - radius, centre.y() - radius, 2 * radius, 2 * radius),
               Qt.AlignCenter, str(n))


# A card's window grows to show every step's control, up to this tall ...
TALLEST_SHOT = 1600
# ... and past this much growing, the page is scrolled first, its highest
# step's control brought up to near the top (the page's title goes)
SCROLL_PAST = 400


def _fit_steps(shots, page: str, steps):
    """(scroll, grow): where to scroll the page and how much taller than
    SHOT the window has to be for every step's control on the page to be
    in the shot at once -- the Suits page's bHaptics card sits far under
    her body, My Avatar Remote's Height box under the board. (The card
    then shows the window a little smaller.) Controls outside the page (the
    sidebar's) are always in it."""
    area = shots.ui.views[page]
    inner = area.widget() if hasattr(area, "widget") else None
    if inner is None:
        return 0, 0
    tops, bottoms = [], []
    for step in steps:
        for t in ((step.target,) if isinstance(step.target, str) else step.target):
            w = shots._find(page, t)
            if w is not None and inner.isAncestorOf(w):
                y = w.mapTo(inner, QPoint(0, 0)).y()
                tops.append(y)
                bottoms.append(y + w.height())
    if not bottoms:
        return 0, 0
    view = area.viewport().height()
    scroll = 0
    if max(bottoms) + 16 - view > SCROLL_PAST:
        scroll = max(0, min(tops) - 24)
    grow = max(bottoms) + 16 - scroll - view
    return scroll, max(0, min(grow, TALLEST_SHOT - SHOT[1]))


def _blocked(ring: QRectF, others, x0: float, x1: float) -> bool:
    """Whether a level arrow at `ring`'s middle row from x0 to x1 would
    cross another step's ring."""
    lane = QRectF(min(x0, x1), ring.center().y() - 2, abs(x1 - x0), 4)
    return any(o is not ring and o.intersects(lane) for o in others)


def _route(ring: QRectF, rings, left_edge: float, right_edge: float):
    """(side, from_above) for a step's arrow: the side nearer its control,
    unless an arrow from there would cross another step's ring and one from
    the other side wouldn't; blocked both ways, it comes down onto the
    ring's top from the nearer side."""
    near = "L" if ring.center().x() < GW / 2 else "R"
    far = "R" if near == "L" else "L"
    clear = {"L": not _blocked(ring, rings, left_edge, ring.left()),
             "R": not _blocked(ring, rings, ring.right(), right_edge)}
    if clear[near]:
        return near, False
    if clear[far]:
        return far, False
    return near, True


def draw_shot(spec, shots, title: str, body: str) -> Image.Image:
    """One page's card: the real page in its window in the middle, the
    headline over it, and each step beside the window at the height of the
    control it is about -- on the nearer side -- pointing at it, which glows."""
    _, page, art, kicker, headline, first = spec
    colour = QColor(_feature_art(art)[1])
    switched = first if first and first.startswith("feature_") else None
    if switched:                  # off in the demo: on for this card only
        shots.controller.set_feature_enabled(switched, True)
        shots.pump(200)
    page = shots.show(page)
    steps = next(s for name, s in page_steps.STEPS.items() if shots.resolve(name) == page)
    if first == "open a chain":
        # one of app_shots' demo toys with its chain open: how a toy is tuned
        shots.open_chain("Lovense Lush 3")
    scroll, grow = _fit_steps(shots, page, steps)
    if grow:
        shots.ui.window.resize(SHOT[0], SHOT[1] + grow)
        shots.pump(200)
    if scroll:
        shots.scroll_to(page, scroll)
    shot = _pil(shots.ui.window.grab().toImage())
    rects = []
    for step in steps:
        targets = (step.target,) if isinstance(step.target, str) else step.target
        found = [shots.anchor(page, t) for t in targets]
        if None in found:
            raise SystemExit(f"{page}: nothing on it is {targets[found.index(None)]!r} "
                             "-- bring ui/page_steps.py up to date")
        r = found[0]
        for more in found[1:]:
            r = r.united(more)
        rects.append(r)
    if scroll:                              # the next card starts at the top ...
        shots.scroll_to(page, 0)
    if grow:                                # ... and at SHOT again
        shots.ui.window.resize(*SHOT)
        shots.pump(200)
    if switched:
        shots.controller.set_feature_enabled(switched, False)
        shots.pump(200)

    wy = 186
    win = _window(shot, title, body)
    k = min(SHOT_SCALE, (GH - 122 - FOOT_GAP - wy) / win.height)   # clear of the footer
    win = win.resize((round(win.width * k), round(win.height * k)), Image.LANCZOS)
    wx = (GW - win.width) // 2
    out = _pil(_ground(GW, GH, GW / 2, wy + win.height / 2, 1100, 620))
    _lifted(out, win, wx, wy, colour.name())
    rings = [QRectF(wx + r.x() * k, wy + (BAR + r.y()) * k, r.width() * k,
                    r.height() * k).adjusted(-6, -6, 6, 6) for r in rects]
    # the window dimmed a little, the steps' controls left lit
    dim = _qimage(GW, GH)
    g = _painter(dim)
    g.setPen(Qt.NoPen)
    g.setBrush(QColor(0, 0, 0, 105))
    g.setClipRect(QRectF(wx, wy + BAR * k, win.width, win.height - BAR * k))   # not the title bar
    g.drawRoundedRect(QRectF(wx, wy, win.width, win.height), RADIUS * k, RADIUS * k)
    g.setClipping(False)
    g.setCompositionMode(QPainter.CompositionMode_Clear)
    for ring in rings:
        g.drawRoundedRect(ring, 10, 10)
    g.end()
    out.alpha_composite(_pil(dim))
    halo = _qimage(GW, GH)
    g = _painter(halo)
    g.setBrush(Qt.NoBrush)
    g.setPen(QPen(colour, 12))
    for ring in rings:
        g.drawRoundedRect(ring, 10, 10)
    g.end()
    out.alpha_composite(_blurred(_pil(halo), 10, 0.9))

    top = _qimage(GW, GH)
    g = _painter(top)
    f_kick, f_head, f_label, f_hint = QFont(body), QFont(body), QFont(body), QFont(body)
    f_kick.setPixelSize(26)
    f_kick.setBold(True)
    f_kick.setLetterSpacing(QFont.AbsoluteSpacing, 6)
    f_head.setPixelSize(56)
    f_head.setWeight(QFont.DemiBold)
    f_label.setPixelSize(30)
    f_label.setWeight(QFont.DemiBold)
    f_hint.setPixelSize(23)
    g.setFont(f_kick)
    g.setPen(colour)
    g.drawText(QRectF(0, 38, GW, 34), Qt.AlignCenter, kicker)
    g.setFont(f_head)
    g.setPen(QColor(T.NEON["txt"]))
    g.drawText(QRectF(0, 74, GW, 76), Qt.AlignCenter, headline)

    # the steps: beside the window on the side nearer their control (unless
    # their arrow would cross another's ring from there), at its height --
    # a little above, for an arrow coming down onto it -- pushed apart
    # where two would overlap
    radius, gap = 20, 14
    width = wx - 64 - 2 * radius - gap - 40
    blocks = {"L": [], "R": []}
    for n, (step, ring) in enumerate(zip(steps, rings), 1):
        g.setFont(f_label)
        lh = _wrapped(g, 0, 0, width, step.label, False)
        g.setFont(f_hint)
        hh = _wrapped(g, 0, 0, width, step.hint, False)
        side, above = _route(ring, rings, wx, wx + win.width)
        y = ring.top() - 90 if above else ring.center().y() - 20
        blocks[side].append([y, n, step, ring, lh, hh, above])
    for side, items in blocks.items():
        items.sort(key=lambda b: b[0])
        floor = wy
        for b in items:
            b[0] = max(b[0], floor)
            floor = b[0] + b[4] + b[5] + 30
        ceiling = wy + win.height
        for b in reversed(items):
            b[0] = min(b[0], ceiling - b[4] - b[5])
            ceiling = b[0] - 30
        for y, n, step, ring, lh, hh, above in items:
            if side == "L":
                bx = 64 + radius
                tx = bx + radius + gap
            else:
                bx = wx + win.width + 40 + radius
                tx = bx + radius + gap
            _badge(g, QPointF(bx, y + 20), radius, n, colour)
            g.setFont(f_label)
            g.setPen(QColor(T.NEON["txt"]))
            _wrapped(g, tx, y, width, step.label, True)
            g.setFont(f_hint)
            g.setPen(QColor(T.NEON["muted"]))
            _wrapped(g, tx, y + lh + 2, width, step.hint, True)
            g.setBrush(Qt.NoBrush)
            g.setPen(QPen(colour, 3))
            g.drawRoundedRect(ring, 10, 10)
            if side == "L":
                line = QFontMetricsF(f_label).boundingRect(
                    QRectF(0, 0, width, 2000), _WRAP, step.label)
                start = QPointF(min(tx + line.width() + 16, wx - 12), y + 20)
                end = QPointF(ring.left() - 3, ring.center().y())
            else:
                start = QPointF(bx - radius - 12, y + 20)
                end = QPointF(ring.right() + 3, ring.center().y())
            if above:
                end = QPointF(ring.center().x(), ring.top() - 3)
            _arrow(g, start, end, colour, above)
    g.end()
    out.alpha_composite(_pil(top))
    _footer(out, title, body)
    return out.convert("RGB")


def draw_overview(shots, title: str, body: str) -> Image.Image:
    """The gallery's first card: every page fanned out under the slogan,
    with everything OGP drives in a row of chips."""
    out = _pil(_ground(GW, GH, GW / 2, 640, 1150, 560))
    for page, degrees, scale, cx, cy in FAN:
        win = _window(_pil(shots.page(page)), title, body)
        win = win.resize((round(win.width * scale), round(win.height * scale)), Image.LANCZOS)
        win = win.rotate(-degrees, resample=Image.BICUBIC, expand=True)
        _lifted(out, win, round(GW * cx - win.width / 2), round(cy - win.height / 2),
                T.NEON["accent"], 0.18)

    top = _qimage(GW, GH)
    g = _painter(top)
    f = QFont(body)
    f.setPixelSize(70)
    f.setWeight(QFont.DemiBold)
    g.setFont(f)
    g.setPen(QColor(T.NEON["txt"]))
    g.drawText(QRectF(0, 70, GW, 90), Qt.AlignCenter, site.TAGLINE)
    f = QFont(body)
    f.setPixelSize(30)
    chip_h, chip_gap = 58, 22
    widths = [_chip_width(label, f, chip_h) for _, label in FAN_CHIPS]
    x = (GW - sum(widths) - chip_gap * (len(widths) - 1)) / 2
    for (what, label), width in zip(FAN_CHIPS, widths):
        _chip(g, x, 180, what, label, f, chip_h)
        x += width + chip_gap
    g.end()
    out.alpha_composite(_pil(top))
    _footer(out, title, body, slogan=False)
    return out.convert("RGB")


# ---------------------------------------------------------------------------
# The check sheet: every zone on the banner, then each crop as VRChat shows it
# ---------------------------------------------------------------------------

def _clip(img: Image.Image, path: QPainterPath, ground: str) -> Image.Image:
    """`img` inside `path` on `ground`, cut to the path's bounds."""
    mask = _qimage(img.width, img.height)
    g = _painter(mask)
    g.fillPath(path, QColor("white"))
    g.end()
    out = Image.new("RGB", img.size, ground)
    out.paste(img, (0, 0), _pil(mask).getchannel("A"))
    r = path.boundingRect().toAlignedRect()
    return out.crop((r.left(), r.top(), r.right() + 1, r.bottom() + 1))


def _framed(img: Image.Image) -> Image.Image:
    out = img.copy()
    ImageDraw.Draw(out).rectangle((0, 0, out.width - 1, out.height - 1), outline=T.NEON["line"])
    return out


def _circle(img: Image.Image, size: int, ground: str) -> Image.Image:
    small = img.resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size * 4, size * 4), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, size * 4 - 1, size * 4 - 1), fill=255)
    out = Image.new("RGB", (size, size), ground)
    out.paste(small, (0, 0), mask.resize((size, size), Image.LANCZOS))
    return out


def _zone_overlay(banner: Image.Image, body: str) -> Image.Image:
    pal = T.PALETTE
    over = _qimage(W, H)
    g = _painter(over)
    f = QFont(body)
    f.setPixelSize(26)
    f.setBold(True)

    def outline(path, colour, dash=None, label=None, at=None, width=4):
        pen = QPen(QColor(colour), width)
        if dash:
            pen.setDashPattern(dash)
        g.setPen(pen)
        g.setBrush(Qt.NoBrush)
        g.drawPath(path)
        if label:
            g.setFont(f)
            r = QRectF(at[0], at[1], g.fontMetrics().horizontalAdvance(label) + 20, 36)
            g.setPen(Qt.NoPen)
            g.setBrush(QColor(0, 0, 0, 190))
            g.drawRoundedRect(r, 8, 8)
            g.setPen(QColor(colour))
            g.drawText(r, Qt.AlignCenter, label)

    def hline(y, x0=0, x1=W):
        p = QPainterPath(QPointF(x0, y))
        p.lineTo(x1, y)
        return p

    band = QPainterPath()
    band.addRect(QRectF(BAND[0], BAND[1], BAND[2] - BAND[0], BAND[3] - BAND[1]))
    outline(band, pal["grey"][0], [3, 3], "nameplate, long name: sometimes", (12, BAND[3] - 44), 3)
    outline(top_rounded(*ARCH), pal["red"][0], [3, 3], "behind the plate: never", (ARCH[0] + 260, ARCH[3] - 44), 3)
    outline(hline(GROUP_PAGE[0]), pal["purple"][0], [6, 4], "group page in game", (12, GROUP_PAGE[0] + 6), 3)
    outline(hline(GROUP_PAGE[1]), pal["purple"][0], [6, 4], width=3)
    outline(hline(COMPACT_TOP), pal["blue"][0], [6, 4], "compact card in game: from here down", (12, COMPACT_TOP + 6), 3)
    outline(top_rounded(*EXPANDED), pal["amber"][0], label="nameplate, menu open", at=(EXPANDED[0] + 8, EXPANDED[1] - 44))
    outline(top_rounded(*DOME), pal["cyan"][0], label="nameplate, menu closed", at=(DOME[0] + 740, DOME[1] - 44))
    outline(hline(LONG_NAME_Y, DOME[0] + 60, DOME[2] - 60), pal["cyan"][0], [4, 4], width=2)
    outline(name_zone(), "#ffffff", [2, 2], width=2)
    g.end()
    out = banner.convert("RGBA")
    out.alpha_composite(_pil(over))
    return out.convert("RGB")


def _nameplate_overlay(nameplate: Image.Image) -> Image.Image:
    """The nameplate's image with its Anchored template's zones outlined."""
    pal = T.PALETTE
    over = _qimage(NW, NH)
    g = _painter(over)
    for path, colour, dash in (
            (top_rounded(*NP_EXPANDED), pal["amber"][0], None),
            (top_rounded(*NP_ALWAYS), pal["cyan"][0], None),
            (top_rounded(NP_EXPANDED[2], 0, NW, NP_BOTTOM, 0, 0), pal["grey"][0], [3, 3])):
        pen = QPen(QColor(colour), 4)
        if dash:
            pen.setDashPattern(dash)
        g.setPen(pen)
        g.setBrush(Qt.NoBrush)
        g.drawPath(path)
    shade = QColor(0, 0, 0, 150)            # the bleed, never shown
    g.fillRect(QRectF(0, NP_BOTTOM, NW, NH - NP_BOTTOM), shade)
    g.end()
    out = nameplate.convert("RGBA")
    out.alpha_composite(_pil(over))
    return out.convert("RGB")


def draw_sheet(banner: Image.Image, group_icon: Image.Image, nameplate: Image.Image,
               body: str) -> Image.Image:
    M, ground = 40, T.NEON["panel"]
    plate = "#1b1a20"                       # VRChat's nameplate grey, for the crops
    np_k = W / NW
    np_zones = _nameplate_overlay(nameplate).resize((W, round(NH * np_k)), Image.LANCZOS)
    np_short = _clip(nameplate, top_rounded(*NP_ALWAYS), plate)
    np_open = _clip(nameplate, top_rounded(*NP_EXPANDED), plate)
    np_long = nameplate.crop((0, 0, NW, NP_BOTTOM))
    np_open = np_open.resize((round(np_open.width * 0.62), round(np_open.height * 0.62)),
                             Image.LANCZOS)
    np_long = np_long.resize((round(np_long.width * 0.62), round(np_long.height * 0.62)),
                             Image.LANCZOS)
    closed = _clip(banner, top_rounded(*DOME), plate)
    opened = _clip(banner, top_rounded(*EXPANDED), plate)
    page = banner.crop((0, GROUP_PAGE[0], W, GROUP_PAGE[1]))
    page = Image.blend(Image.new("RGB", page.size, "black"), page, GROUP_PAGE_DIM)
    card = _clip(banner, top_rounded(0, COMPACT_TOP, W, H, 87, 87), plate)
    thumb = banner.resize(LIST_THUMB, Image.LANCZOS)

    k = 0.62
    closed = closed.resize((round(closed.width * k), round(closed.height * k)), Image.LANCZOS)
    opened = opened.resize((round(opened.width * k), round(opened.height * k)), Image.LANCZOS)
    page = page.resize((W // 2, round(page.height / 2)), Image.LANCZOS)
    card = card.resize((round(card.width * 0.3), round(card.height * 0.3)), Image.LANCZOS)

    rows = [
        [("Nameplate, menu closed", closed), ("Nameplate, menu open", opened)],
        [("Group page in game (dimmed)", page), ("Compact card in game", card)],
        [("Website group list, 256 x 144", thumb), ("Icon, 256", _circle(group_icon, 256, ground)),
         ("Icon, 96", _circle(group_icon, 96, ground)), ("Icon, 48", _circle(group_icon, 48, ground))],
        [("Nameplate banner, Anchored (2048 x 385): always visible (cyan), expanded "
          "(amber), long names (grey), bleed (shaded)", np_zones)],
        [("Its nameplate, short name", np_short), ("Expanded", np_open)],
        [("Long name", np_long)],
    ]
    label_h, gap = 48, 36
    height = M + 60 + H + gap
    for row in rows:
        height += label_h + max(img.height for _, img in row) + gap
    sheet = Image.new("RGB", (W + 2 * M, height + M), ground)

    canvas = _qimage(*sheet.size)
    g = _painter(canvas)
    f = QFont(body)
    f.setPixelSize(30)
    f.setBold(True)
    g.setFont(f)
    g.setPen(QColor(T.NEON["txt"]))
    g.drawText(QRectF(M, M, W, 44), Qt.AlignLeft | Qt.AlignVCenter,
               "OGP group banner — where VRChat shows what (2000 x 1125)")
    f.setBold(False)
    f.setPixelSize(22)
    g.setFont(f)
    g.setPen(QColor(T.NEON["muted"]))
    g.drawText(QRectF(M, M + 44, W, 30), Qt.AlignLeft | Qt.AlignVCenter,
               "Zones: VRChat's live template (2026-09-10; the August draft's long-name band "
               "and arch) and the live client (tokage-lab.com). Dotted white: where the name "
               "has to fit.")
    sheet.paste(_zone_overlay(banner, body), (M, M + 80))
    y = M + 80 + H + gap
    f.setPixelSize(24)
    g.setFont(f)
    for row in rows:
        x = M
        tallest = max(img.height for _, img in row)
        for label, img in row:
            g.drawText(QRectF(x, y, max(img.width + 200, 1200), label_h - 8),
                       Qt.AlignLeft | Qt.AlignBottom, label)
            sheet.paste(_framed(img) if not label.startswith("Icon") else img, (x, y + label_h))
            x += img.width + 2 * gap
        y += label_h + tallest + gap
    g.end()
    sheet = sheet.convert("RGBA")
    sheet.alpha_composite(_pil(canvas))
    return sheet.convert("RGB")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sheet", type=Path, help="also write a check sheet of every crop here")
    args = ap.parse_args()
    app = QApplication.instance() or QApplication(sys.argv[:1])   # widgets: the real app
    title = site._load_font(icon.FONT)
    if not title:
        print(f"Could not load {icon.FONT}", file=sys.stderr)
        return 1
    body = site._load_font(site.SEGOE) or title
    OUT.mkdir(parents=True, exist_ok=True)
    banner = draw_banner(title, body)
    nameplate = draw_nameplate(title, body)
    group_icon = draw_icon(title)
    banner.save(OUT / "banner.png", optimize=True)
    nameplate.save(OUT / "nameplate.png", optimize=True)
    group_icon.save(OUT / "icon.png", optimize=True)
    shots = app_shots.open_app(*SHOT)
    cards = ["gallery-1-overview.png"]
    for n, spec in enumerate(SHOTS, 2):
        cards.append(f"gallery-{n}-{spec[0]}.png")
        draw_shot(spec, shots, title, body).save(OUT / cards[-1], optimize=True)
    # last, so its pages are as the cards left them (Toys with a toy open)
    draw_overview(shots, title, body).save(OUT / cards[0], optimize=True)
    for old in OUT.glob("gallery-*.png"):          # cards this run no longer draws
        if old.name not in cards:
            old.unlink()
    print(f"wrote banner.png, nameplate.png, icon.png, {', '.join(cards)} to {OUT}")
    if args.sheet:
        draw_sheet(banner, group_icon, nameplate, body).save(args.sheet)
        print(f"wrote {args.sheet}")
    del app
    return 0


if __name__ == "__main__":
    sys.exit(main())
