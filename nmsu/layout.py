"""Measured text and the drawing primitives every job builds from.

Coordinates are points, origin at the artboard's top-left, y growing down.
Text is measured with HarfBuzz against the same font files the renderer
uses, so a line that passes the fit check here is the line that prints.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from functools import cache
from pathlib import Path as FilePath

import segno
import uharfbuzz as hb
from fontTools.ttLib import TTFont
from PIL import Image as PILImage

from .brand import AGGIE_CRIMSON, BLACK, FIT_MARGIN, QR_QUIET_MODULES, WHITE_SANDS, LogoArt, Paint, Style


# --------------------------------------------------------- measurement ----

@cache
def _shaper(path: str) -> tuple[hb.Font, int]:
    face = hb.Face(hb.Blob.from_file_path(path))
    return hb.Font(face), face.upem


@cache
def _cap_em(path: str) -> float:
    font = TTFont(path)
    return float(font["OS/2"].sCapHeight) / float(font["head"].unitsPerEm)


def cap_height(style: Style) -> float:
    """Cap height in pt, for centering text on what the eye sees."""
    return _cap_em(str(style.face.file)) * style.size


def _shaped(s: str, style: Style) -> tuple[hb.Font, hb.Buffer, float]:
    """The line shaped in its face, and the pt that one font unit comes to."""
    font, upem = _shaper(str(style.face.file))
    buf = hb.Buffer()
    buf.add_str(s)
    buf.guess_segment_properties()
    hb.shape(font, buf, {"kern": True, "liga": True})
    return font, buf, style.size / upem


def text_width(s: str, style: Style) -> float:
    _, buf, unit = _shaped(s, style)
    return sum(p.x_advance for p in buf.glyph_positions) * unit


def ink_box(s: str, style: Style) -> tuple[float, float, float, float]:
    """Where a line's ink falls: left, top, right and bottom, measured from
    the start of the line on its baseline, with y growing down. text_width
    is the line's advance, which is what centers it on its cx; the ink of a
    script or italic face leans out past that, so the two centers differ."""
    font, buf, unit = _shaped(s, style)
    pen = 0
    xs: list[int] = []
    ys: list[int] = []
    for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
        ext = font.get_glyph_extents(info.codepoint)
        if ext is not None and ext.width and ext.height:
            left, top = pen + pos.x_offset + ext.x_bearing, pos.y_offset + ext.y_bearing
            xs += [left, left + ext.width]
            ys += [-top, -(top + ext.height)]
        pen += pos.x_advance
    if not xs:
        raise ValueError(f"{s!r} draws nothing in {style.face.postscript}")
    return min(xs) * unit, min(ys) * unit, max(xs) * unit, max(ys) * unit


def _greedy(words: list[str], style: Style, max_w: float) -> list[str]:
    lines: list[str] = []
    cur = ""
    for w in words:
        trial = f"{cur} {w}" if cur else w
        if cur and text_width(trial, style) > max_w:
            lines.append(cur)
            cur = w
        else:
            cur = trial
    return lines + [cur]


def wrap(text: str, style: Style, max_w: float) -> list[str]:
    """Wrap into the fewest lines that fit, then rebalance them so centered
    text doesn't end on a one-word stub. Newlines in `text` are kept."""
    limit = max_w * FIT_MARGIN
    out: list[str] = []
    for para in text.split("\n"):
        words = para.split()
        n = len(_greedy(words, style, limit))
        lo, hi = 0.0, limit
        for _ in range(30):
            mid = (lo + hi) / 2
            if len(_greedy(words, style, mid)) <= n:
                hi = mid
            else:
                lo = mid
        out += _greedy(words, style, hi)
    return out


class Overflow(Exception):
    pass


# ---------------------------------------------------------- primitives ----

@dataclass
class Rect:
    name: str
    x: float
    y: float
    w: float
    h: float
    r: float = 0
    fill: Paint | None = None
    stroke: Paint | None = None
    sw: float = 0


@dataclass
class Circle:
    name: str
    cx: float
    cy: float
    r: float
    fill: Paint | None = None
    stroke: Paint | None = None
    sw: float = 0


@dataclass
class Path:
    name: str
    pts: list[tuple[float, float]]
    closed: bool = False
    fill: Paint | None = None
    stroke: Paint | None = None
    sw: float = 0


@dataclass
class Text:
    """Centered lines in one style, anchored on the first baseline.

    gaps[i] is extra space above line i on top of the style's leading. It
    lets one text frame hold a list whose items wrap, with a little air
    between items so a wrapped line doesn't read as a new item.
    max_w is the width of the box the text has to fit inside; the line is
    measured against it the moment the Text is built.
    """
    name: str
    lines: list[str]
    cx: float
    y: float
    style: Style
    max_w: float
    gaps: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.gaps:
            self.gaps = [0.0] * len(self.lines)
        if len(self.gaps) != len(self.lines):
            raise ValueError(f"{self.name}: {len(self.gaps)} gaps for {len(self.lines)} lines")
        for line in self.lines:
            if not line.strip():
                raise ValueError(f"{self.name}: empty line (use gaps for space)")
            w = text_width(line, self.style)
            if w > self.max_w * FIT_MARGIN + 0.01:
                raise Overflow(f"{self.name}: {line!r} is {w:.1f}pt wide, "
                               f"its box allows {self.max_w * FIT_MARGIN:.1f}pt")

    def baselines(self) -> list[float]:
        ys, y = [], self.y
        for i, g in enumerate(self.gaps):
            if i:
                y += self.style.leading + g
            ys.append(y)
        return ys

    def leads(self) -> list[float]:
        return [self.style.leading + g for g in self.gaps]

    @property
    def last_baseline(self) -> float:
        return self.baselines()[-1]

    def ink(self) -> tuple[float, float, float, float]:
        """The box around the letters themselves on the artboard: x0, y0, x1, y1."""
        boxes = []
        for line, base in zip(self.lines, self.baselines()):
            start = self.cx - text_width(line, self.style) / 2
            left, top, right, bottom = ink_box(line, self.style)
            boxes.append((start + left, base + top, start + right, base + bottom))
        return (min(b[0] for b in boxes), min(b[1] for b in boxes),
                max(b[2] for b in boxes), max(b[3] for b in boxes))


@dataclass
class Image:
    """A raster photo or graphic drawn at x, y, w, h. It has to keep the
    file's proportions: a stretched photo is refused the moment it's built.

    fpo marks a stand-in, "for position only": a file too small for the
    medium that a designer swaps for the real one before the piece goes out.
    The resolution floor doesn't apply to it, publish lists it in its report,
    and its name in Illustrator starts with "FPO"."""
    name: str
    file: FilePath
    x: float
    y: float
    w: float
    h: float
    fpo: bool = False
    px: tuple[int, int] = field(init=False)

    def __post_init__(self) -> None:
        with PILImage.open(self.file) as im:
            self.px = im.size
        pw, ph = self.px
        if abs((self.w / self.h) / (pw / ph) - 1) > 0.005:
            raise ValueError(f"{self.name}: {self.w:g} x {self.h:g} would stretch a {pw} x {ph} image")

    @property
    def density(self) -> float:
        """Image pixels per artboard unit at this size (x 72 for ppi in print)."""
        return self.px[0] / self.w

    @property
    def label(self) -> str:
        return f"FPO - {self.name}" if self.fpo else self.name


@dataclass
class PhotoSlot:
    """An empty frame for a photo we don't have yet, drawn the way designers
    draw placeholders: a light box with an X through it. In Illustrator it's
    a group whose frame rectangle can become the photo's clipping mask.

    The lint treats it as the photo it will become: nothing may sit on it,
    and its placeholder colors don't count toward the page's color."""
    name: str
    x: float
    y: float
    w: float
    h: float

    def parts(self) -> list[Rect | Path]:
        x0, y0, x1, y1 = self.x, self.y, self.x + self.w, self.y + self.h
        line = Paint(AGGIE_CRIMSON, 30)
        return [Rect("frame", x0, y0, self.w, self.h, fill=Paint(AGGIE_CRIMSON, 8)),
                Path("placeholder", [(x0, y0), (x1, y1)], stroke=line, sw=1),
                Path("placeholder", [(x1, y0), (x0, y1)], stroke=line, sw=1)]


@dataclass
class Logo:
    """An NMSU logo file, placed as provided with its artwork's top-left at
    x, y and its artwork h tall. Width follows from the artwork's proportions."""
    name: str
    art: LogoArt
    x: float
    y: float
    h: float

    @property
    def w(self) -> float:
        return self.h * self.art.aspect

    @property
    def clear_space(self) -> float:
        """The height of the S in "State" at this size."""
        return self.art.s_height * self.h / self.art.box[3]


@dataclass
class QRCode:
    """A QR code and its quiet zone, drawn as plain rectangles so it stays
    vector in every output. module is one module's size in artboard units;
    on screens, keep it and x, y whole pixels so modules land on the pixel
    grid. Error correction is Q (25%), for screens seen at an angle."""
    name: str
    data: str
    x: float
    y: float
    module: float
    paint: Paint = field(default_factory=lambda: Paint(BLACK))
    background: Paint = field(default_factory=lambda: Paint(WHITE_SANDS))
    matrix: list[list[bool]] = field(init=False)

    def __post_init__(self) -> None:
        qr = segno.make_qr(self.data, error="q", boost_error=False)
        self.matrix = [[bool(v) for v in row] for row in qr.matrix]

    @property
    def size(self) -> float:
        return (len(self.matrix) + 2 * QR_QUIET_MODULES) * self.module

    def rects(self) -> list[Rect]:
        """The quiet zone, then one rectangle per horizontal run of dark modules."""
        m, q = self.module, QR_QUIET_MODULES
        out = [Rect("quiet zone", self.x, self.y, self.size, self.size, fill=self.background)]
        for r, row in enumerate(self.matrix):
            c = 0
            while c < len(row):
                if not row[c]:
                    c += 1
                    continue
                start = c
                while c < len(row) and row[c]:
                    c += 1
                out.append(Rect(f"modules {r + 1}.{start + 1}", self.x + (q + start) * m, self.y + (q + r) * m,
                                (c - start) * m, m, fill=self.paint))
        return out


class Edge(Enum):
    """A side of the screen a layer can slide in from."""
    LEFT = "left"
    RIGHT = "right"


@dataclass(frozen=True)
class SlideIn:
    """Enters from past the left or right edge of the screen and slows to a
    stop where the layout put it. Times are in seconds from the first frame."""
    start: float
    duration: float
    edge: Edge = Edge.LEFT


@dataclass(frozen=True)
class FadeIn:
    start: float
    duration: float


@dataclass(frozen=True)
class FadeOut:
    """Fades away where it stands, slowly at first, and is gone for the rest
    of the piece. The published still is the last frame, so a layer that has
    left isn't in it; in Illustrator it's a hidden layer."""
    start: float
    duration: float


Entrance = SlideIn | FadeIn
Exit = FadeOut


@dataclass(frozen=True)
class Motion:
    """How long an animated screen piece runs and at what frame rate. Each
    layer's entrance says when it comes in and its exit when it leaves, and
    the last frame, where every layer has stopped or gone, is the published
    still.

    The MP4 leaves looping to whatever plays it. gif_fps asks for a GIF as
    well, at that frame rate, which loops forever on its own wherever it's
    shown. A GIF holds 256 colors and no sound, and it's many times the
    MP4's size, so it's only written when it's asked for."""
    seconds: float
    fps: int = 30
    gif_fps: int | None = None

    def __post_init__(self) -> None:
        if self.gif_fps is not None and (self.gif_fps <= 0 or 100 % self.gif_fps):
            raise ValueError(f"a GIF times its frames in hundredths of a second, so {self.gif_fps} frames a "
                             f"second can't be kept; use 10, 20, 25 or 50")

    @property
    def frames(self) -> int:
        return round(self.seconds * self.fps)

    @property
    def gif_frames(self) -> int:
        return round(self.seconds * (self.gif_fps or 0))


@dataclass
class Group:
    """A group of items, or with layer=True one of the document's layers. On
    an animated screen piece, a layer can have an entrance and an exit; a
    layer without an entrance is there from the first frame, and one without
    an exit stays to the last."""
    name: str
    items: list[Item]
    layer: bool = False
    locked: bool = False
    entrance: Entrance | None = None
    exit: Exit | None = None

    def __post_init__(self) -> None:
        if (self.entrance or self.exit) and not self.layer:
            raise ValueError(f"{self.name}: only a layer can have an entrance or an exit")


Leaf = Rect | Circle | Path | Text | Image | PhotoSlot | Logo | QRCode
Item = Leaf | Group
# What ends up as a photo on the page, now or once a designer fills it.
Picture = Image | PhotoSlot


# ------------------------------------------------------------- helpers ----

def arrow_down(name: str, x: float, y1: float, y2: float, paint: Paint, sw: float,
               head_len: float = 6.5, head_half_w: float = 3.75) -> Group:
    """A vertical connector whose arrowhead tip lands exactly on y2. Heads are
    filled triangles rather than stroke markers, because Illustrator can't
    script arrowheads and drops SVG markers on import."""
    return Group(name, [
        Path("shaft", [(x, y1), (x, y2 - head_len + 0.5)], stroke=paint, sw=sw),
        Path("head", [(x - head_half_w, y2 - head_len), (x + head_half_w, y2 - head_len), (x, y2)],
             closed=True, fill=paint),
    ])


def center_ink(texts: list[Text], cx: float, cy: float) -> None:
    """Move a stack of texts so that the ink of each one is centered on cx
    and the ink of the whole stack on cy. For display type that has to look
    centered on a screen or a panel, in a face whose letters lean or swing
    past their own widths. The texts stay centered live type; only their
    anchors move, and they keep their spacing from each other."""
    for t in texts:
        x0, _, x1, _ = t.ink()
        t.cx += cx - (x0 + x1) / 2
    boxes = [t.ink() for t in texts]
    dy = cy - (min(b[1] for b in boxes) + max(b[3] for b in boxes)) / 2
    for t in texts:
        t.y += dy


def centered_stack(name: str, box: Rect, runs: list[tuple[str, Style]], pad: float = 8) -> list[Text]:
    """Wrap each run to the box and center the whole stack on the box,
    measuring from the first line's cap height to the last baseline, which
    is where the eye judges vertical centering."""
    inner = box.w - 2 * pad
    wrapped = [(wrap(t, s, inner), s) for t, s in runs]
    span = cap_height(wrapped[0][1])
    for i, (lines, s) in enumerate(wrapped):
        span += (len(lines) - 1) * s.leading + (s.leading if i else 0)
    y = box.y + (box.h - span) / 2 + cap_height(wrapped[0][1])
    out = []
    for i, (lines, s) in enumerate(wrapped):
        if i:
            y += s.leading
        t = Text(f"{name} {i + 1}", lines, box.x + box.w / 2, y, s, inner)
        out.append(t)
        y = t.last_baseline
    return out
