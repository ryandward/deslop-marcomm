"""Publishing: the one way a design leaves this repo.

publish() lints the layout, writes the SVG and the Illustrator build script,
renders the PDF and PNGs, lints the render, and proves the Illustrator script
rebuilds the same picture. Files only reach out_dir if every step passes; a
rejected render stays in out_dir/.staging/ so we can look at what failed.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from collections.abc import Callable
from functools import cache
from pathlib import Path as FilePath
from xml.sax.saxutils import escape

from PIL import Image as PILImage
from PIL.GifImagePlugin import GifImageFile

from .brand import FACES, FONT_DIR, PALETTE, ROOT, WHITE_SANDS, LogoArt, Medium, Paint, Swatch
from .layout import (Circle, Edge, FadeIn, Group, Image, Item, Logo, Motion, Path, PhotoSlot, QRCode, Rect, SlideIn,
                     Text, text_width)
from .lint import BrandViolation, Finding, flatten, lint_model, lint_render

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)

CACHE = ROOT / ".cache"
MOCK = ROOT / "tools" / "illustrator_mock.js"


# ----------------------------------------------------------------- SVG ----

def _id(name: str) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in name).strip("_")


def _paint_attrs(fill: Paint | None, stroke: Paint | None, sw: float) -> str:
    a = f'fill="{fill.hex}"' if fill else 'fill="none"'
    if stroke:
        a += f' stroke="{stroke.hex}" stroke-width="{sw:g}" stroke-linejoin="round"'
    return a


def _svg_item(it: Item, depth: int, hidden: bool = False) -> list[str]:
    pad = "  " * depth
    if isinstance(it, Group):
        layer = f' inkscape:groupmode="layer" inkscape:label="{escape(it.name)}"' if it.layer else ""
        hide = ' style="display:none"' if hidden else ""
        out = [f'{pad}<g id="{_id(it.name)}"{layer}{hide}>']
        for child in it.items:
            out += _svg_item(child, depth + 1)
        return out + [f"{pad}</g>"]
    if isinstance(it, Rect):
        r = f' rx="{it.r:g}" ry="{it.r:g}"' if it.r else ""
        return [f'{pad}<rect x="{it.x:.2f}" y="{it.y:.2f}" width="{it.w:.2f}" height="{it.h:.2f}"{r} '
                f'{_paint_attrs(it.fill, it.stroke, it.sw)}/>']
    if isinstance(it, Circle):
        return [f'{pad}<circle cx="{it.cx:.2f}" cy="{it.cy:.2f}" r="{it.r:g}" '
                f'{_paint_attrs(it.fill, it.stroke, it.sw)}/>']
    if isinstance(it, Path):
        d = "M" + " L".join(f"{x:.2f},{y:.2f}" for x, y in it.pts) + (" Z" if it.closed else "")
        return [f'{pad}<path d="{d}" {_paint_attrs(it.fill, it.stroke, it.sw)}/>']
    if isinstance(it, Image):
        # Embedded, so the SVG is one self-contained file to hand over.
        data = base64.b64encode(it.file.read_bytes()).decode()
        mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}[it.file.suffix.lower()]
        return [f'{pad}<image id="{_id(it.label)}" x="{it.x:.2f}" y="{it.y:.2f}" width="{it.w:.2f}" '
                f'height="{it.h:.2f}" preserveAspectRatio="none" xlink:href="data:{mime};base64,{data}"/>']
    if isinstance(it, Logo):
        bx, by, _, bh = it.art.box
        k = it.h / bh
        return [f'{pad}<g id="{_id(it.name)}" transform="translate({it.x - bx * k:.3f} {it.y - by * k:.3f}) '
                f'scale({k:.6f})">', _logo_markup(str(it.art.file)), f"{pad}</g>"]
    if isinstance(it, QRCode):
        out = [f'{pad}<g id="{_id(it.name)}">']
        for module_run in it.rects():
            out += _svg_item(module_run, depth + 1)
        return out + [f"{pad}</g>"]
    if isinstance(it, PhotoSlot):
        out = [f'{pad}<g id="{_id(it.name)}">']
        for part in it.parts():
            out += _svg_item(part, depth + 1)
        return out + [f"{pad}</g>"]
    # Each line is its own <text> at a measured left edge, so every renderer,
    # Illustrator included, puts it exactly where the lint measured it.
    # Illustrator matches the PostScript name; browsers fall through to the
    # family name plus weight. A halo goes behind every line first, as a
    # round-joined outline in the halo color.
    s = it.style
    font = (f'font-family="{s.face.postscript}, {s.face.family}" font-weight="{s.face.weight}" '
            f'font-size="{s.size:g}"')
    placed = [(escape(line), it.cx - text_width(line, s) / 2, y) for line, y in zip(it.lines, it.baselines())]
    paints = [f'fill="{s.paint.hex}"']
    if s.halo:
        paints.insert(0, f'fill="{s.halo.hex}" stroke="{s.halo.hex}" stroke-width="{2 * s.halo_width:.2f}" '
                         f'stroke-linejoin="round" stroke-linecap="round"')
    out = [f'{pad}<g id="{_id(it.name)}">']
    for paint in paints:
        out += [f'{pad}  <text x="{x:.2f}" y="{y:.2f}" {font} {paint}>{line}</text>' for line, x, y in placed]
    return out + [f"{pad}</g>"]


@cache
def _logo_markup(path: str) -> str:
    """A logo file's artwork as SVG markup, unchanged except that its CSS
    classes become presentation attributes. NMSU's files each define their
    own .cls-1, .st0 and so on, so inlining them as-is would let one logo's
    classes recolor another's."""
    root = ET.parse(path).getroot()
    rules: dict[str, dict[str, str]] = {}
    for style in root.iter(f"{{{SVG_NS}}}style"):
        for selectors, body in re.findall(r"([^{}]+)\{([^}]*)\}", style.text or ""):
            props = dict((k.strip(), v.strip()) for k, v in
                         (decl.split(":", 1) for decl in body.split(";") if ":" in decl))
            for sel in selectors.split(","):
                if sel.strip().startswith("."):
                    rules.setdefault(sel.strip()[1:], {}).update(props)
    parts = []
    for child in root:
        if child.tag.split("}")[-1] in ("defs", "style", "title", "desc", "metadata"):
            continue
        for el in child.iter():
            for cls in el.attrib.pop("class", "").split():
                for k, v in rules.get(cls, {}).items():
                    el.set(k, v)
            el.attrib.pop("id", None)
            el.attrib.pop("data-name", None)
        parts.append(ET.tostring(child, encoding="unicode"))
    return "".join(parts)


def write_svg(path: FilePath, layers: list[Group], width: float, height: float, title: str, *,
              hide_exited: bool = True) -> None:
    """Write the layers as one SVG. A layer that leaves before an animated
    piece ends is written as a hidden layer, so the SVG shows the last frame
    and still carries everything; hide_exited=False shows every layer."""
    body: list[str] = []
    for layer in layers:
        body += _svg_item(layer, 1, hidden=hide_exited and layer.exit is not None)
    path.write_text("\n".join([
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
        'xmlns:xlink="http://www.w3.org/1999/xlink" '
        # The size in inches is written in full. Rounded to six digits, a 400 x 200
        # artboard came out a hair off 2:1, so it and its viewBox disagreed about
        # the page's shape and a render could gain or lose a row of pixels.
        f'width="{width / 72!r}in" height="{height / 72!r}in" viewBox="0 0 {width:g} {height:g}">',
        f"  <title>{escape(title)}</title>",
        *body,
        "</svg>",
        "",
    ]))


# --------------------------------------------------------- Illustrator ----

JSX_TEMPLATE = r"""//@target illustrator
// Builds "__TITLE__" as a native Illustrator document in NMSU branding.
// Generated by deslop-marcomm; edit the job's build.py, not this file.
//
// Run: Illustrator > File > Scripts > Other Script... > pick this file.
// Then File > Save As... > Adobe Illustrator (.ai).
//
// Colors are global process swatches in an "NMSU Brand" swatch group, so
// recoloring a swatch recolors everything that uses it, and light fills
// are tints of those swatches. Each box and its text are grouped and named.
//
// A photo slot is a group with a light frame and an X. To fill it, place
// the photo, move it under the frame, delete the X, select the photo and
// the frame, and choose Object > Clipping Mask > Make. A placed image whose
// name starts with "FPO" is a low-resolution stand-in: relink it to the
// final file (Links panel > Relink) before the piece goes out.
//
// Type with a halo is a group: live text over a copy of it turned into
// outlines, because a script can't round the corners of a live text stroke.
// If you change the words, delete the halo, copy the new text, and use
// Type > Create Outlines with a round-joined stroke to make a new one.
//
// For an animated piece this builds the last frame. A layer that fades out
// before the end is here too, but hidden: click its eye in the Layers panel
// to see it.

// Set to true on a machine that has Gotham (NMSU's primary typeface).
// Otherwise Montserrat is used, which NMSU approves as its substitute.
var PREFER_GOTHAM = false;

__DATA__

(function () {
    // Photos and logos are linked from the assets folder next to this script.
    var HERE = new File($.fileName).parent.fsName;
    function asset(name) {
        var f = new File(HERE + "/assets/" + name);
        if (!f.exists) throw new Error("Can't find " + f.fsName + ". Keep the assets folder next to this script.");
        return f;
    }

    var savedCoords = app.coordinateSystem;
    app.coordinateSystem = CoordinateSystem.DOCUMENTCOORDINATESYSTEM;

    var doc = app.documents.add(DocumentColorSpace.RGB, W, H);
    // artboardRect is [left, top, right, bottom] with y growing upward; the
    // layout is written top-down from the artboard's top-left corner.
    var ab = doc.artboards[0].artboardRect;
    function X(x) { return ab[0] + x; }
    function Y(y) { return ab[1] - y; }

    var brand = doc.swatchGroups.add();
    brand.name = "NMSU Brand";
    var spots = {};
    for (var i = 0; i < SWATCHES.length; i++) {
        var s = SWATCHES[i];
        var c = new RGBColor();
        c.red = s.rgb[0]; c.green = s.rgb[1]; c.blue = s.rgb[2];
        var spot = doc.spots.add();
        spot.name = s.name;
        spot.colorType = ColorModel.PROCESS;
        spot.color = c;
        brand.addSpot(spot);
        spots[s.name] = spot;
    }
    function paint(p) {
        if (!p) return null;
        var sc = new SpotColor();
        sc.spot = spots[p[0]];
        sc.tint = p[1];
        return sc;
    }

    var fonts = {}, missing = [];
    function font(ps) {
        if (fonts.hasOwnProperty(ps)) return fonts[ps];
        var names = PREFER_GOTHAM && GOTHAM[ps] ? [GOTHAM[ps], ps] : [ps];
        for (var i = 0; i < names.length; i++) {
            try { return (fonts[ps] = app.textFonts.getByName(names[i])); } catch (e) {}
        }
        missing.push(ps);
        return (fonts[ps] = null);
    }

    function finish(p, it) {
        p.name = it.name;
        var f = paint(it.fill), s = paint(it.stroke);
        p.filled = !!f;
        if (f) p.fillColor = f;
        p.stroked = !!s;
        if (s) { p.strokeColor = s; p.strokeWidth = it.sw; p.strokeJoin = StrokeJoin.ROUNDENDJOIN; }
        return p;
    }

    // Point text anchored on its first baseline, centered on cx.
    function setText(t, it, color) {
        t.contents = it.lines.join("\r");
        var r = t.textRange;
        r.paragraphAttributes.justification = Justification.CENTER;
        var a = r.characterAttributes;
        var f = font(it.font);
        if (f) a.textFont = f;
        a.size = it.size;
        a.autoLeading = false;
        a.leading = it.leads[0];
        a.fillColor = paint(color);
        // Extra space above a line is carried as that line's leading.
        for (var k = 1; k < it.leads.length; k++) {
            t.paragraphs[k].characterAttributes.leading = it.leads[k];
        }
        // Point text is anchored on its first baseline; make sure the
        // centered lines straddle cx however the anchor behaved.
        var gb = t.geometricBounds;
        var dx = X(it.cx) - (gb[0] + gb[2]) / 2;
        if (Math.abs(dx) > 0.25) t.translate(dx, 0);
        return t;
    }

    // Fill and stroke every path in a set of type outlines.
    function outline(item, color, width) {
        var i;
        if (item.typename === "GroupItem") {
            for (i = 0; i < item.pageItems.length; i++) outline(item.pageItems[i], color, width);
        } else if (item.typename === "CompoundPathItem") {
            for (i = 0; i < item.pathItems.length; i++) outline(item.pathItems[i], color, width);
        } else if (item.typename === "PathItem") {
            item.filled = true; item.fillColor = color;
            item.stroked = true; item.strokeColor = color; item.strokeWidth = width;
            item.strokeJoin = StrokeJoin.ROUNDENDJOIN; item.strokeCap = StrokeCap.ROUNDENDCAP;
        }
    }

    function draw(parent, it) {
        var p;
        if (it.kind === "group") {
            var g = parent.groupItems.add();
            g.name = it.name;
            for (var i = 0; i < it.items.length; i++) draw(g, it.items[i]);
        } else if (it.kind === "rect") {
            p = it.r ? parent.pathItems.roundedRectangle(Y(it.y), X(it.x), it.w, it.h, it.r, it.r)
                     : parent.pathItems.rectangle(Y(it.y), X(it.x), it.w, it.h);
            finish(p, it);
        } else if (it.kind === "circle") {
            p = parent.pathItems.ellipse(Y(it.cy - it.r), X(it.cx - it.r), 2 * it.r, 2 * it.r);
            finish(p, it);
        } else if (it.kind === "path") {
            p = parent.pathItems.add();
            var pts = [];
            for (var j = 0; j < it.pts.length; j++) pts.push([X(it.pts[j][0]), Y(it.pts[j][1])]);
            p.setEntirePath(pts);
            p.closed = it.closed;
            finish(p, it);
        } else if (it.kind === "image") {
            // Linked; embed it from the Links panel to make the .ai self-contained.
            p = parent.placedItems.add();
            p.file = asset(it.file);
            p.name = it.name;
            p.width = it.w;
            p.height = it.h;
            p.position = [X(it.x), Y(it.y)];
        } else if (it.kind === "logo") {
            // NMSU's own logo file, imported as vector art and only scaled.
            var lg = parent.groupItems.createFromFile(asset(it.file));
            lg.name = it.name;
            lg.width = it.w;
            lg.height = it.h;
            lg.position = [X(it.x), Y(it.y)];
        } else if (it.kind === "text") {
            var into = parent;
            if (it.halo) {
                into = parent.groupItems.add();
                into.name = it.name;
                var halo = setText(into.textFrames.pointText([X(it.cx), Y(it.y)]), it, it.halo).createOutline();
                halo.name = it.name + " halo";
                outline(halo, paint(it.halo), it.haloStroke);
            }
            setText(into.textFrames.pointText([X(it.cx), Y(it.y)]), it, it.paint).name = it.name;
        }
    }

    // LAYERS runs bottom to top, and layers.add() stacks each new one on top.
    // A layer is hidden or locked only after it's drawn, because Illustrator
    // refuses to draw into a layer that is either.
    for (var n = 0; n < LAYERS.length; n++) {
        var layer = n === 0 ? doc.layers[0] : doc.layers.add();
        layer.name = LAYERS[n].name;
        for (var m = 0; m < LAYERS[n].items.length; m++) draw(layer, LAYERS[n].items[m]);
        layer.visible = LAYERS[n].visible;
        layer.locked = LAYERS[n].locked;
    }

    app.coordinateSystem = savedCoords;
    doc.selection = null;
    app.redraw();
    if (missing.length) {
        alert("Built, but these fonts are not installed:\n  " + missing.join("\n  ") +
              "\n\nInstall them from brand/fonts in deslop-marcomm (all are free on Google " +
              "Fonts), or set PREFER_GOTHAM = true if Gotham is installed, then run again.");
    }
})();
"""


def _paint_ref(p: Paint | None) -> list[object] | None:
    return [p.swatch.name, p.tint] if p else None


def _jsx_item(it: Item) -> dict[str, object]:
    if isinstance(it, Group):
        return {"kind": "group", "name": it.name, "items": [_jsx_item(c) for c in it.items]}
    if isinstance(it, Rect):
        return {"kind": "rect", "name": it.name, "x": it.x, "y": it.y, "w": it.w, "h": it.h, "r": it.r,
                "fill": _paint_ref(it.fill), "stroke": _paint_ref(it.stroke), "sw": it.sw}
    if isinstance(it, Circle):
        return {"kind": "circle", "name": it.name, "cx": it.cx, "cy": it.cy, "r": it.r,
                "fill": _paint_ref(it.fill), "stroke": _paint_ref(it.stroke), "sw": it.sw}
    if isinstance(it, Path):
        return {"kind": "path", "name": it.name, "pts": [list(pt) for pt in it.pts], "closed": it.closed,
                "fill": _paint_ref(it.fill), "stroke": _paint_ref(it.stroke), "sw": it.sw}
    if isinstance(it, Image):
        return {"kind": "image", "name": it.label, "file": it.file.name, "x": it.x, "y": it.y, "w": it.w, "h": it.h}
    if isinstance(it, Logo):
        return {"kind": "logo", "name": it.name, "file": it.art.file.name, "x": it.x, "y": it.y,
                "w": it.w, "h": it.h}
    if isinstance(it, QRCode):
        return {"kind": "group", "name": it.name, "items": [_jsx_item(r) for r in it.rects()]}
    if isinstance(it, PhotoSlot):
        return {"kind": "group", "name": it.name, "items": [_jsx_item(p) for p in it.parts()]}
    s = it.style
    return {"kind": "text", "name": it.name, "lines": it.lines, "cx": it.cx, "y": it.y,
            "font": s.face.postscript, "size": s.size, "leads": it.leads(), "paint": _paint_ref(s.paint),
            "halo": _paint_ref(s.halo), "haloStroke": 2 * s.halo_width}


def _round(o: object) -> object:
    if isinstance(o, float):
        return round(o, 2)
    if isinstance(o, list):
        return [_round(v) for v in o]
    if isinstance(o, dict):
        return {k: _round(v) for k, v in o.items()}
    return o


def write_jsx(path: FilePath, layers: list[Group], width: float, height: float, title: str) -> None:
    def swatch(s: Swatch) -> dict[str, object]:
        return {"name": s.name, "rgb": list(s.rgb)}
    data: dict[str, object] = {
        "W": width, "H": height, "GOTHAM": {f.postscript: f.gotham for f in FACES if f.gotham},
        "SWATCHES": [swatch(s) for s in PALETTE],
        "LAYERS": [{"name": l.name, "locked": l.locked, "visible": l.exit is None,
                    "items": [_jsx_item(c) for c in l.items]} for l in layers],
    }
    decls = "\n".join(f"var {k} = {json.dumps(_round(v), ensure_ascii=True)};" for k, v in data.items())
    path.write_text(JSX_TEMPLATE.replace("__TITLE__", title.replace('"', "'")).replace("__DATA__", decls))


# -------------------------------------------------------------- assets ----

def _normalized_logo(art: LogoArt) -> str:
    """The logo file with its canvas (viewBox) trimmed to the artwork and
    every byte of the artwork itself left alone. Illustrator sizes an
    imported SVG by its artwork, so this keeps the .jsx, the SVG and the
    mock all measuring the same box."""
    text = art.file.read_text()
    bx, by, bw, bh = art.box
    svg_tag = re.search(r"<svg\b[^>]*>", text)
    assert svg_tag, art.file
    tag = re.sub(r'viewBox="[^"]*"', f'viewBox="{bx:g} {by:g} {bw:g} {bh:g}"', svg_tag.group(0))
    return text[:svg_tag.start()] + tag + text[svg_tag.end():]


def write_assets(layers: list[Group], out: FilePath) -> list[FilePath]:
    """Copy every photo and logo the design uses into out/, under the names
    the Illustrator script links to."""
    written: dict[str, FilePath] = {}
    for _, it in flatten(layers):
        if isinstance(it, Image):
            name, src = it.file.name, it.file
        elif isinstance(it, Logo):
            name, src = it.art.file.name, it.art.file
        else:
            continue
        if name in written:
            if written[name] != src:
                raise ValueError(f"two different assets are both named {name}")
            continue
        out.mkdir(parents=True, exist_ok=True)
        if isinstance(it, Logo):
            (out / name).write_text(_normalized_logo(it.art))
        else:
            shutil.copyfile(src, out / name)
        written[name] = src
    return [out / n for n in written]


# -------------------------------------------------------------- render ----

def _tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"`{name}` is not installed; publish needs inkscape, node and magick")
    return found


def font_env() -> dict[str, str]:
    """Point fontconfig at the repo's fonts and nothing else, so renders use
    the exact files the lint measured, whatever is installed system-wide."""
    CACHE.mkdir(exist_ok=True)
    conf = CACHE / "fonts.conf"
    conf.write_text('<?xml version="1.0"?>\n<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
                    f"<fontconfig>\n  <dir>{escape(str(FONT_DIR))}</dir>\n"
                    f"  <cachedir>{escape(str(CACHE / 'fontconfig'))}</cachedir>\n</fontconfig>\n")
    return {**os.environ, "FONTCONFIG_FILE": str(conf)}


def _inkscape(svg: FilePath, out: FilePath, *extra: str) -> None:
    subprocess.run([_tool("inkscape"), str(svg), f"--export-filename={out}", *extra],
                   env=font_env(), check=True, capture_output=True)


def _png_size(medium: Medium, width: float) -> str:
    """Screens get exactly one pixel per artboard unit; print previews 200 dpi."""
    return f"--export-width={round(width)}" if medium is Medium.SCREEN else "--export-dpi=200"


def render(svg: FilePath, stem: str, out_dir: FilePath, medium: Medium, width: float) -> list[FilePath]:
    pdf, png, gray = (out_dir / f"{stem}.pdf", out_dir / f"{stem}.png", out_dir / f"{stem}_grayscale.png")
    _inkscape(svg, pdf, "--export-type=pdf")
    _inkscape(svg, png, "--export-type=png", _png_size(medium, width))
    # NMSU: "check that the design works in black and white". A person has
    # to judge that one, so we hand them the grayscale render to look at.
    subprocess.run([_tool("magick"), str(png), "-colorspace", "Gray", str(gray)], check=True)
    return [pdf, png, gray]


def _pixels_differing(a: FilePath, b: FilePath) -> float:
    res = subprocess.run([_tool("magick"), "compare", "-metric", "AE", "-fuzz", "10%", str(a), str(b), "null:"],
                         capture_output=True, text=True)
    if res.returncode > 1:
        raise RuntimeError(f"magick compare failed: {res.stderr.strip()}")
    return float(res.stderr.split()[0])


def verify_jsx(jsx: FilePath, svg: FilePath, work: FilePath, width: float,
               everything: FilePath | None = None) -> None:
    """Run the Illustrator script against a strict mock of Illustrator's DOM
    under both artboard coordinate conventions, redraw what it built, and
    require the result to match the SVG pixel for pixel (10% fuzz for
    anti-aliasing). When the script builds hidden layers, `everything` is an
    SVG with every layer showing, and the mock's redraw with its hidden
    layers turned on has to match that too, so what's hidden is proven the
    same way as what shows. The mock can only hold the script to our model of
    the Illustrator API; a real Illustrator run is still the final word."""
    size = f"--export-width={round(min(width * 150 / 72, 2400))}"
    views = [("", svg)] + ([("all", everything)] if everything else [])
    for show, reference in views:
        ref = work / f"verify_ref{show}.png"
        _inkscape(reference, ref, "--export-type=png", size)
        for mode in ("cc", "legacy"):
            rebuilt_svg, rebuilt_png = work / f"verify_{mode}{show}.svg", work / f"verify_{mode}{show}.png"
            res = subprocess.run([_tool("node"), str(MOCK), str(jsx), str(rebuilt_svg), mode, *([show] if show else [])],
                                 capture_output=True, text=True)
            if res.returncode:
                raise RuntimeError(f"Illustrator script failed on the mock ({mode}):\n{res.stderr}")
            _inkscape(rebuilt_svg, rebuilt_png, "--export-type=png", size, "--export-background=white")
            diff = _pixels_differing(ref, rebuilt_png)
            if diff:
                what = "with its hidden layers showing, draws" if show else "draws"
                raise RuntimeError(f"Illustrator script ({mode} coordinates) {what} something different from "
                                   f"the SVG: {diff:.0f} pixels differ; see {work}")


# -------------------------------------------------------------- motion ----

def _eased(t: float, start: float, duration: float) -> float:
    """How far an entrance has come at time t, from 0 to 1. Ease-out cubic,
    so it moves fast at first and settles into its stop."""
    p = min(max((t - start) / duration, 0.0), 1.0)
    return 1 - (1 - p) ** 3


def _arrived(layer: Group, t: float) -> float:
    """How far a layer's entrance has come at time t: 0 before it starts, 1
    once the layer is where the layout put it."""
    e = layer.entrance
    return 1.0 if e is None else _eased(t, e.start, e.duration)


def _gone(layer: Group, t: float) -> float:
    """How far a layer's exit has gone at time t: 0 while it's fully here, 1
    once it has left. An entrance run backwards, so it lets go slowly and
    then goes quickly."""
    x = layer.exit
    return 0.0 if x is None else min(max((t - x.start) / x.duration, 0.0), 1.0) ** 3


def on_screen(layer: Group, t: float) -> bool:
    return _arrived(layer, t) > 0 and _gone(layer, t) < 1


def scenes(layers: list[Group], motion: Motion | None) -> list[list[Group]]:
    """Every set of layers that shares the screen in some frame, in the order
    the sets first appear. A still piece is one scene. The lint judges each
    scene as a picture of its own, so a layer that leaves before the end is
    still held to the rules while it's there, and type is checked against
    what's really behind it at the time."""
    if motion is None:
        return [layers]
    seen: dict[tuple[int, ...], None] = {}
    for n in range(motion.frames):
        seen.setdefault(tuple(i for i, layer in enumerate(layers) if on_screen(layer, n / motion.fps)))
    return [[layers[i] for i in key] for key in seen]


def _fullest(shown: list[list[Group]]) -> list[list[Group]]:
    """The scenes that aren't just part of a fuller one. A piece that builds
    up layer by layer has its colors measured once everything has arrived,
    not halfway through the build."""
    ids = [frozenset(id(layer) for layer in scene) for scene in shown]
    return [scene for scene, a in zip(shown, ids) if not any(a < b for b in ids)]


FrameAt = Callable[[float], PILImage.Image]


def _compositor(layers: list[Group], width: float, height: float, title: str, work: FilePath) -> FrameAt:
    """Render each layer once, alone, on a transparent page, and return a
    function that builds the frame at any time by moving and fading those
    renders, which is exact for layers that only slide and fade. The MP4 and
    the GIF are both cut from it, so they can't show different animations."""
    w, h = round(width), round(height)
    plates: list[tuple[PILImage.Image, Group, int, int]] = []
    for i, layer in enumerate(layers):
        svg, png = work / f"motion_layer_{i}.svg", work / f"motion_layer_{i}.png"
        write_svg(svg, [layer], width, height, title, hide_exited=False)
        _inkscape(svg, png, "--export-type=png", f"--export-width={w}", "--export-background-opacity=0")
        with PILImage.open(png) as im:
            plate = im.convert("RGBA")
        box = plate.getchannel("A").getbbox()
        plates.append((plate, layer, box[0] if box else 0, box[2] if box else 0))

    def frame(t: float) -> PILImage.Image:
        canvas = PILImage.new("RGBA", (w, h))
        for plate, layer, left, right in plates:
            if not on_screen(layer, t):
                continue
            e, k = layer.entrance, _arrived(layer, t)
            opacity = 1 - _gone(layer, t)
            if k < 1 and isinstance(e, SlideIn):
                # Starts just off the screen: its right edge on the screen's
                # left edge, or its left edge on the screen's right edge.
                dx = (-right if e.edge is Edge.LEFT else w - left) * (1 - k)
                plate = plate.transform(plate.size, PILImage.Transform.AFFINE, (1, 0, -dx, 0, 1, 0),
                                        resample=PILImage.Resampling.BILINEAR)
            elif k < 1 and isinstance(e, FadeIn):
                opacity *= k
            if opacity < 1:
                plate = plate.copy()
                plate.putalpha(plate.getchannel("A").point(lambda a: round(a * opacity)))
            canvas.alpha_composite(plate)
        return canvas.convert("RGB")

    return frame


def _encode(frame: FrameAt, frames: int, fps: int, size: tuple[int, int], out: FilePath,
            *codec: str) -> PILImage.Image:
    """Pipe `frames` frames at `fps` through ffmpeg into `out`, and hand back the last one."""
    encoder = subprocess.Popen(
        [_tool("ffmpeg"), "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}",
         "-r", str(fps), "-i", "-", *codec, str(out)],
        stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert encoder.stdin is not None
    last = frame(0)
    for n in range(frames):
        last = frame(n / fps)
        encoder.stdin.write(last.tobytes())
    encoder.stdin.close()
    if encoder.wait():
        raise RuntimeError(f"ffmpeg failed: {encoder.stderr.read().decode() if encoder.stderr else ''}")
    return last


def render_video(frame: FrameAt, motion: Motion, width: float, height: float,
                 work: FilePath, mp4: FilePath, still: FilePath) -> None:
    """Encode the animation as H.264. The last frame has to match the
    published still, and the file has to hold the frames we sent."""
    w, h = round(width), round(height)
    last = _encode(frame, motion.frames, motion.fps, (w, h), mp4, "-c:v", "libx264", "-preset", "slow",
                   "-crf", "16", "-pix_fmt", "yuv420p", "-movflags", "+faststart")
    last_png = work / "motion_last_frame.png"
    last.save(last_png)
    diff = _pixels_differing(still, last_png)
    if diff:
        raise RuntimeError(f"the video's last frame differs from the still in {diff:.0f} pixels; see {work}")
    probe = subprocess.run([_tool("ffprobe"), "-v", "error", "-select_streams", "v:0", "-count_frames",
                            "-show_entries", "stream=width,height,nb_read_frames", "-of", "json", str(mp4)],
                           capture_output=True, text=True, check=True)
    stream = json.loads(probe.stdout)["streams"][0]
    got = (stream["width"], stream["height"], int(stream["nb_read_frames"]))
    if got != (w, h, motion.frames):
        raise RuntimeError(f"{mp4.name} is {got[0]} x {got[1]} with {got[2]} frames, "
                           f"expected {w} x {h} with {motion.frames}")


# A GIF has 256 colors for the whole piece. An ordered dither keeps a photo's
# grain still from frame to frame, where an error-diffusing one would shimmer,
# and it packs to less than half the size.
GIF_DITHER = "dither=bayer:bayer_scale=5:diff_mode=rectangle"
# HOUSE: a GIF can't hold a render exactly, so its last frame is held to the
# still by color distance instead: on average under 1% of full scale away.
GIF_MAX_ERROR = 0.01


def render_gif(frame: FrameAt, motion: Motion, width: float, height: float,
               work: FilePath, gif: FilePath, still: FilePath) -> None:
    """Encode the animation as a GIF that loops forever. The frames go to a
    lossless file first, so the palette is chosen from the exact colors of
    the whole piece and ffmpeg never has to hold every frame in memory. The
    GIF has to say it loops, run for the right time at the right size, and
    end on the still as nearly as 256 colors allow."""
    assert motion.gif_fps is not None
    w, h = round(width), round(height)
    exact, palette = work / "motion_gif_frames.mkv", work / "motion_gif_palette.png"
    _encode(frame, motion.gif_frames, motion.gif_fps, (w, h), exact, "-c:v", "ffv1")
    for step in (["-i", str(exact), "-vf", "palettegen=stats_mode=full", str(palette)],
                 ["-i", str(exact), "-i", str(palette), "-lavfi", f"paletteuse={GIF_DITHER}", "-loop", "0", str(gif)]):
        res = subprocess.run([_tool("ffmpeg"), "-v", "error", "-y", *step], capture_output=True, text=True)
        if res.returncode:
            raise RuntimeError(f"ffmpeg failed: {res.stderr}")
    exact.unlink()

    last_png = work / "motion_gif_last_frame.png"
    with PILImage.open(gif) as im:
        # Only a GIF has frames to count and a loop count to read.
        if not isinstance(im, GifImageFile):
            raise RuntimeError(f"{gif.name} came out as {im.format}, not a GIF")
        got = (im.size, im.n_frames, im.info.get("loop"))
        centiseconds = 0
        for n in range(im.n_frames):
            im.seek(n)
            centiseconds += round(im.info["duration"] / 10)
        im.convert("RGB").save(last_png)
    want = ((w, h), motion.gif_frames, 0)
    if got != want:
        raise RuntimeError(f"{gif.name} is {got[0]} with {got[1]} frames and loop count {got[2]}, expected "
                           f"{want[0]} with {want[1]} frames and loop count 0, which means forever")
    if centiseconds != round(motion.gif_frames * 100 / motion.gif_fps):
        raise RuntimeError(f"{gif.name} runs {centiseconds / 100:g} s, expected {motion.gif_frames / motion.gif_fps:g} s")
    res = subprocess.run([_tool("magick"), "compare", "-metric", "MAE", str(still), str(last_png), "null:"],
                         capture_output=True, text=True)
    if res.returncode > 1:
        raise RuntimeError(f"magick compare failed: {res.stderr.strip()}")
    found = re.search(r"\(([0-9.eE+-]+)\)", res.stderr)
    assert found, res.stderr
    if float(found.group(1)) > GIF_MAX_ERROR:
        raise RuntimeError(f"the GIF's last frame is {float(found.group(1)):.1%} of full scale away from the "
                           f"still on average, over the {GIF_MAX_ERROR:.0%} allowed; see {work}")


def _check_motion(layers: list[Group], medium: Medium, motion: Motion | None) -> None:
    moving = [l for l in layers if l.entrance or l.exit]
    if motion is None:
        if moving:
            raise ValueError(f"{moving[0].name} has an entrance or an exit, but publish wasn't given a Motion")
        return
    if medium is not Medium.SCREEN:
        raise ValueError("only screen pieces can animate")
    last = (motion.frames - 1) / motion.fps
    for l in moving:
        arrived = l.entrance.start + l.entrance.duration if l.entrance else 0.0
        if arrived > last:
            raise ValueError(f"{l.name} is still moving at the end ({last:g} s), so the piece would never "
                             f"come to rest")
        if l.exit is None:
            continue
        if l.exit.start < arrived:
            raise ValueError(f"{l.name} starts to leave at {l.exit.start:g} s, before it has arrived "
                             f"at {arrived:g} s")
        if l.exit.start + l.exit.duration > last:
            raise ValueError(f"{l.name} is still leaving at the end ({last:g} s), so the piece would never "
                             f"come to rest")


# ------------------------------------------------------------- publish ----

def publish(layers: list[Group], *, width: float, height: float, out_dir: FilePath, stem: str,
            title: str, medium: Medium = Medium.PRINT, motion: Motion | None = None) -> None:
    page = Group("Background", [Rect("Page", 0, 0, width, height, fill=Paint(WHITE_SANDS))],
                 layer=True, locked=True)
    layers = [page, *layers]
    _check_motion(layers, medium, motion)
    # The still is the last frame: every layer that doesn't leave.
    still = [l for l in layers if l.exit is None]
    shown = scenes(layers, motion)

    problems, model = lint_model(layers, medium, shown)
    if problems:
        raise BrandViolation(problems)

    out_dir.mkdir(parents=True, exist_ok=True)
    staging = out_dir / ".staging"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir()
    svg, jsx = staging / f"{stem}.svg", staging / f"{stem}_build.jsx"
    write_svg(svg, layers, width, height, title)
    write_jsx(jsx, layers, width, height, title)
    assets = write_assets(layers, staging / "assets")
    rendered = render(svg, stem, staging, medium, width)

    problems, shares = lint_render(staging / f"{stem}.png", still, width)
    # A scene with layers that leave isn't in the still, so it gets a render
    # of its own and the same checks.
    for n, scene in enumerate(_fullest(shown)):
        if all(l.exit is None for l in scene):
            continue
        scene_svg, scene_png = staging / f"scene_{n}.svg", staging / f"scene_{n}.png"
        write_svg(scene_svg, scene, width, height, title, hide_exited=False)
        _inkscape(scene_svg, scene_png, "--export-type=png", _png_size(medium, width))
        together = ", ".join(l.name for l in scene if l is not page)
        problems += [Finding(f.rule, f.where, f"{f.detail} (while {together} share the screen)")
                     for f in lint_render(scene_png, scene, width)[0]]
    if problems:
        raise BrandViolation(problems + [Finding("rejected", str(staging), "renders kept here to inspect")])
    everything = None
    if len(still) < len(layers):
        everything = staging / "verify_everything.svg"
        write_svg(everything, layers, width, height, title, hide_exited=False)
    verify_jsx(jsx, svg, staging, width, everything)
    if motion:
        frame = _compositor(layers, width, height, title, staging)
        mp4 = staging / f"{stem}.mp4"
        render_video(frame, motion, width, height, staging, mp4, staging / f"{stem}.png")
        rendered.append(mp4)
        if motion.gif_fps:
            gif = staging / f"{stem}.gif"
            render_gif(frame, motion, width, height, staging, gif, staging / f"{stem}.png")
            rendered.append(gif)

    for f in (svg, jsx, *rendered):
        f.replace(out_dir / f.name)
    shutil.rmtree(out_dir / "assets", ignore_errors=True)
    if assets:
        (staging / "assets").replace(out_dir / "assets")
    shutil.rmtree(staging)

    print(f"published {title!r} to {out_dir}")
    if medium is Medium.SCREEN:
        print(f"  artboard  {width:g} x {height:g} px, for screens")
    else:
        print(f"  artboard  {width:g} x {height:g} pt ({width / 72:.2f} x {height / 72:.2f} in), for print")
    unit = "px" if medium is Medium.SCREEN else "pt"
    print(f"  type      sizes {model.sizes} {unit}, styles {model.styles}")
    print(f"  contrast  lowest text contrast {model.min_contrast:.2f}:1")
    print("  color     " + ", ".join(f"{s.name.removeprefix('NMSU ')} {v:.0%}"
                                      for s, v in sorted(shares.items(), key=lambda kv: -kv[1])))
    for _, it in flatten(layers):
        if isinstance(it, Image) and it.fpo:
            have = f"{it.density * 72:.0f} ppi" if medium is Medium.PRINT else f"{it.density:.2f} px per px"
            print(f"  FPO       {it.name} is a stand-in at {have}; swap in the final file before it goes out")
    slots = [it.name for _, it in flatten(layers) if isinstance(it, PhotoSlot)]
    if slots:
        print(f"  photos    {len(slots)} empty photo slots for a designer to fill")
    print("  verified  Illustrator script rebuilds the SVG on the DOM mock (both coordinate conventions)")
    if motion:
        print(f"  motion    {motion.seconds:g} s at {motion.fps} fps, ending on the still")
        if motion.gif_fps:
            size = (out_dir / f"{stem}.gif").stat().st_size / 1e6
            print(f"  gif       {motion.gif_frames} frames at {motion.gif_fps} fps, loops forever, {size:.1f} MB")
        for l in layers:
            if l.entrance:
                how = (f"slides in from the {l.entrance.edge.value}" if isinstance(l.entrance, SlideIn)
                       else "fades in")
                print(f"            {l.name} {how} at {l.entrance.start:g}-{l.entrance.start + l.entrance.duration:g} s")
            if l.exit:
                print(f"            {l.name} fades out at {l.exit.start:g}-{l.exit.start + l.exit.duration:g} s "
                      f"(a hidden layer in Illustrator)")
    print(f"  look at   {out_dir / (stem + '.png')} and {out_dir / (stem + '_grayscale.png')}")
