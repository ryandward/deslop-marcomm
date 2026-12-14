// Runs a generated Illustrator build script against a strict mock of the
// Illustrator DOM, then redraws what it built as SVG so nmsu.export can diff
// it against the real SVG. Strict means reading or writing a property the
// mock doesn't model throws, so a misspelled API name fails here instead of
// in front of someone in Illustrator.
//
// The mock encodes our understanding of Illustrator's scripting API. When a
// real Illustrator run disagrees with it, fix the mock to match Illustrator
// first, then fix the emitter until publish passes again.
//
// usage: node illustrator_mock.js build.jsx out.svg [cc|legacy] [all]
//   cc      artboardRect [0, 0, W, -H]  (Illustrator CS6 and later)
//   legacy  artboardRect [0, H, W, 0]   (older documents and versions)
//   all     redraw hidden layers too, as if every eye in the Layers panel
//           were on, so nmsu.export can check what the script hid
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const [jsxPath, outPath, mode = "cc", show = ""] = process.argv.slice(2);
if (!["cc", "legacy"].includes(mode) || !["", "all"].includes(show)) throw new Error(`bad arguments: ${mode} ${show}`);

function strict(obj, label) {
  return new Proxy(obj, {
    get(t, k) {
      if (typeof k === "symbol" || k in t) return t[k];
      throw new Error(`${label}: no property '${String(k)}'`);
    },
    set(t, k, v) {
      if (!(k in t)) throw new Error(`${label}: cannot set unknown '${String(k)}'`);
      t[k] = v;
      return true;
    },
  });
}

const Enum = (name, keys) => strict(Object.fromEntries(keys.map((k) => [k, `${name}.${k}`])), name);
const ctx = {
  DocumentColorSpace: Enum("DocumentColorSpace", ["RGB", "CMYK"]),
  CoordinateSystem: Enum("CoordinateSystem", ["DOCUMENTCOORDINATESYSTEM", "ARTBOARDCOORDINATESYSTEM"]),
  ColorModel: Enum("ColorModel", ["PROCESS", "SPOT", "REGISTRATION"]),
  Justification: Enum("Justification", ["LEFT", "CENTER", "RIGHT"]),
  StrokeJoin: Enum("StrokeJoin", ["ROUNDENDJOIN", "MITERENDJOIN", "BEVELENDJOIN"]),
  StrokeCap: Enum("StrokeCap", ["BUTTENDCAP", "ROUNDENDCAP", "PROJECTINGENDCAP"]),
  RGBColor: function () { return strict({ red: 0, green: 0, blue: 0, typename: "RGBColor" }, "RGBColor"); },
  SpotColor: function () { return strict({ spot: null, tint: 100, typename: "SpotColor" }, "SpotColor"); },
  alert: (m) => console.log("ALERT:", m),
};

let DOC = null;
// The fonts installed on the mock's machine: PostScript name -> [family, weight].
const FONTS = { "Montserrat-Regular": ["Montserrat", 400], "Montserrat-Medium": ["Montserrat", 500],
  "Montserrat-SemiBold": ["Montserrat", 600], "Montserrat-Bold": ["Montserrat", 700],
  "Montserrat-ExtraBold": ["Montserrat", 800], "Montserrat-Black": ["Montserrat", 900],
  "Graduate-Regular": ["Graduate", 400], "KaushanScript-Regular": ["Kaushan Script", 400] };
const fontsInstalled = Object.keys(FONTS);

function pathItem(points, closed) {
  return strict({ kind: "path", r: 0, box: null, name: "", pts: points, closed, filled: true, fillColor: null,
    stroked: false, strokeColor: null, strokeWidth: 1, strokeJoin: null,
    setEntirePath(p) { this.pts = p; } }, "PathItem");
}

// writable() throws when the layer that would receive new art is locked or
// hidden, which Illustrator refuses with "Target layer cannot be modified".
function container(label, writable) {
  const items = [];
  const c = { name: "", items, locked: false };
  c.groupItems = strict({
    add() {
      writable();
      const g = strict({ kind: "group", ...container("GroupItem", writable) }, "GroupItem"); items.push(g); return g;
    },
    // Illustrator imports the file as vector art; the script then sizes and positions it.
    createFromFile(file) {
      writable();
      if (!file.exists) throw new Error("createFromFile: no such file " + file.fsName);
      const g = strict({ kind: "imported", name: "", file, width: 0, height: 0, position: [0, 0] }, "GroupItem(file)");
      items.push(g); return g;
    },
  }, "GroupItems");
  c.placedItems = strict({ add() {
    writable();
    const p = strict({ kind: "placed", name: "", file: null, width: 0, height: 0, position: [0, 0] }, "PlacedItem");
    items.push(p); return p;
  } }, "PlacedItems");
  const rect = (top, left, w, h, r) => {
    writable();
    const p = pathItem([[left, top], [left + w, top], [left + w, top - h], [left, top - h]], true);
    p.kind = "rect"; p.r = r || 0; items.push(p); return p;
  };
  c.pathItems = strict({
    add() { writable(); const p = pathItem([], false); items.push(p); return p; },
    rectangle: (t, l, w, h) => rect(t, l, w, h, 0),
    roundedRectangle: (t, l, w, h, hr, vr) => { if (hr !== vr) throw new Error("radii"); return rect(t, l, w, h, hr); },
    ellipse(top, left, w, h) { writable(); const p = pathItem([], true); p.kind = "ellipse"; p.box = [left, top, w, h]; items.push(p); return p; },
  }, "PathItems");
  c.textFrames = strict({
    pointText(anchor) {
      writable();
      const ca = strict({ textFont: null, size: 12, autoLeading: true, leading: 14.4, fillColor: null }, "CharacterAttributes");
      const pa = strict({ justification: "Justification.LEFT" }, "ParagraphAttributes");
      const t = { kind: "text", name: "", anchor: anchor.slice(), contents: "", paraLeads: {},
        textRange: strict({ characterAttributes: ca, paragraphAttributes: pa }, "TextRange"),
        translate(dx, dy) { this.anchor[0] += dx; this.anchor[1] += dy; },
        // Illustrator replaces the frame with a group of glyph outlines. The
        // mock keeps the frame inside the group so it can draw the outlines
        // as that text, filled and stroked the way the script set the paths.
        createOutline() {
          writable();
          const i = items.indexOf(this);
          if (i < 0) throw new Error("createOutline: frame not found in its parent");
          const glyphs = strict({ typename: "PathItem", filled: false, fillColor: null, stroked: false,
            strokeColor: null, strokeWidth: 1, strokeJoin: null, strokeCap: null }, "PathItem(outline)");
          const compound = strict({ typename: "CompoundPathItem", pathItems: [glyphs] }, "CompoundPathItem");
          const g = strict({ kind: "outlines", typename: "GroupItem", name: "", text: this, glyphs,
            pageItems: [compound] }, "GroupItem(outlines)");
          items[i] = g;
          return g;
        } };
      // Illustrator keeps a point-text anchor fixed and justifies around it.
      Object.defineProperty(t, "geometricBounds", { get() {
        const half = pa.justification === "Justification.CENTER" ? 0 : 50;
        return [t.anchor[0] - 50 + half, t.anchor[1] + 10, t.anchor[0] + 50 + half, t.anchor[1] - 10];
      } });
      Object.defineProperty(t, "paragraphs", { get() {
        const n = t.contents.split("\r").length;
        return new Proxy([], { get(_, k) {
          const i = Number(k);
          if (!Number.isInteger(i) || i < 0 || i >= n) throw new Error(`paragraphs[${String(k)}] out of range (n=${n})`);
          return strict({ characterAttributes: strict({ set leading(v) { t.paraLeads[i] = v; }, get leading() { return t.paraLeads[i]; } }, "ParaCharAttrs") }, "Paragraph");
        } });
      } });
      const st = strict(t, "TextFrame");
      items.push(st);
      return st;
    },
  }, "TextFrames");
  return c;
}

ctx.$ = strict({ fileName: path.resolve(jsxPath) }, "$");
ctx.File = function (p) {
  const abs = path.resolve(String(p));
  return strict({ fsName: abs, exists: fs.existsSync(abs), parent: strict({ fsName: path.dirname(abs) }, "Folder") }, "File");
};

ctx.app = strict({
  coordinateSystem: "CoordinateSystem.ARTBOARDCOORDINATESYSTEM",
  documents: strict({ add(cs, w, h) {
    const layers = [];
    const mkLayer = () => {
      const l = { kind: "layer", visible: true };
      Object.assign(l, container("Layer", () => {
        if (l.locked || !l.visible) {
          throw new Error(`Target layer cannot be modified: '${l.name}' is ${l.locked ? "locked" : "hidden"}`);
        }
      }));
      return strict(l, "Layer");
    };
    layers.push(mkLayer());
    layers.add = () => { const l = mkLayer(); layers.push(l); return l; };
    const spots = [];
    DOC = strict({
      cs, w, h, layers, selection: [],
      artboards: [strict({ artboardRect: mode === "cc" ? [0, 0, w, -h] : [0, h, w, 0] }, "Artboard")],
      swatchGroups: strict({ add() { return strict({ name: "", spots: [], addSpot(s) { this.spots.push(s); } }, "SwatchGroup"); } }, "SwatchGroups"),
      spots: strict({ add() { const s = strict({ name: "", colorType: null, color: null }, "Spot"); spots.push(s); return s; } }, "Spots"),
    }, "Document");
    return DOC;
  } }, "Documents"),
  textFonts: strict({ getByName(n) { if (!fontsInstalled.includes(n)) throw new Error("no font " + n); return { name: n }; } }, "TextFonts"),
  redraw() {},
}, "Application");

const src = fs.readFileSync(jsxPath, "utf8");
vm.runInNewContext(src, ctx, { filename: jsxPath });

// ---- re-draw what was built, in top-down SVG coordinates ----
const ab = DOC.artboards[0].artboardRect;
const X = (x) => (x - ab[0]).toFixed(2), Y = (y) => (ab[1] - y).toFixed(2);
const hex = (c) => {
  if (!c) return "none";
  const s = c.spot, t = c.tint / 100, rgb = [s.color.red, s.color.green, s.color.blue];
  if (s.colorType !== "ColorModel.PROCESS") throw new Error("swatch not global process: " + s.name);
  return "#" + rgb.map((v) => Math.round(255 - t * (255 - v)).toString(16).padStart(2, "0").toUpperCase()).join("");
};
const paint = (p) => `fill="${p.filled ? hex(p.fillColor) : "none"}"` +
  (p.stroked ? ` stroke="${hex(p.strokeColor)}" stroke-width="${p.strokeWidth}" stroke-linejoin="round"` : "");
const out = [];
let counts = { rect: 0, path: 0, ellipse: 0, text: 0, group: 0, placed: 0, imported: 0, outlines: 0 };
const JOIN = { "StrokeJoin.ROUNDENDJOIN": "round", "StrokeJoin.MITERENDJOIN": "miter", "StrokeJoin.BEVELENDJOIN": "bevel" };
const CAP = { "StrokeCap.ROUNDENDCAP": "round", "StrokeCap.BUTTENDCAP": "butt", "StrokeCap.PROJECTINGENDCAP": "square" };
function emitText(it, paintAttrs) {
  const ca = it.textRange.characterAttributes;
  if (it.textRange.paragraphAttributes.justification !== "Justification.CENTER") throw new Error("not centered: " + it.name);
  if (ca.autoLeading) throw new Error("auto leading left on: " + it.name);
  const [family, weight] = FONTS[ca.textFont.name];
  let y = it.anchor[1];
  it.contents.split("\r").forEach((line, i) => {
    if (i) y -= it.paraLeads[i] ?? ca.leading;
    out.push(`<text x="${X(it.anchor[0])}" y="${Y(y)}" text-anchor="middle" font-family="${family}" font-weight="${weight}" font-size="${ca.size}" ${paintAttrs}>${line.replace(/&/g, "&amp;").replace(/</g, "&lt;")}</text>`);
  });
}
function emit(it) {
  // A hidden layer isn't drawn, unless we were asked to show everything.
  if (it.kind === "layer" && !it.visible && show !== "all") return;
  counts[it.kind === "layer" ? "group" : it.kind]++;
  if (it.kind === "group" || it.kind === "layer") { out.push(`<g data-name="${it.name}">`); it.items.forEach(emit); out.push("</g>"); return; }
  if (it.kind === "placed" || it.kind === "imported") {
    if (!it.file) throw new Error("placed item without a file: " + it.name);
    const [l, t] = it.position;
    const box = `x="${X(l)}" y="${Y(t)}" width="${it.width}" height="${it.height}" preserveAspectRatio="none"`;
    if (it.kind === "imported" && it.file.fsName.endsWith(".svg")) {
      // createFromFile brings an SVG in as vector art, so draw it as vector
      // art too: the file's own <svg>, nested and sized to the item's box.
      const text = fs.readFileSync(it.file.fsName, "utf8");
      if (/<!ENTITY/.test(text)) throw new Error("mock can't nest an SVG that declares entities: " + it.file.fsName);
      const body = text.replace(/<\?xml[^>]*\?>/, "").replace(/<!DOCTYPE[^>]*>/, "");
      out.push(body.replace(/<svg\b[^>]*>/, (tag) =>
        tag.replace(/\s(x|y|width|height|preserveAspectRatio)="[^"]*"/g, "").replace(/^<svg/, `<svg ${box}`)));
      return;
    }
    out.push(`<image ${box} href="${it.file.fsName}"/>`);
    return;
  }
  if (it.kind === "rect") {
    const [l, t] = it.pts[0], [r, b] = it.pts[2];
    out.push(`<rect x="${X(l)}" y="${Y(t)}" width="${(r - l).toFixed(2)}" height="${(t - b).toFixed(2)}" rx="${it.r}" ${paint(it)}/>`);
  } else if (it.kind === "ellipse") {
    const [l, t, w, h] = it.box;
    out.push(`<ellipse cx="${X(l + w / 2)}" cy="${Y(t - h / 2)}" rx="${w / 2}" ry="${h / 2}" ${paint(it)}/>`);
  } else if (it.kind === "path") {
    out.push(`<path d="M${it.pts.map(([x, y]) => `${X(x)},${Y(y)}`).join(" L")}${it.closed ? " Z" : ""}" ${paint(it)}/>`);
  } else if (it.kind === "text") {
    emitText(it, `fill="${hex(it.textRange.characterAttributes.fillColor)}"`);
  } else if (it.kind === "outlines") {
    const g = it.glyphs;
    const fill = g.filled ? hex(g.fillColor) : "none";
    const stroke = g.stroked ? ` stroke="${hex(g.strokeColor)}" stroke-width="${g.strokeWidth}" stroke-linejoin="${JOIN[g.strokeJoin] || "miter"}" stroke-linecap="${CAP[g.strokeCap] || "butt"}"` : "";
    emitText(it.text, `fill="${fill}"${stroke}`);
  }
}
DOC.layers.forEach(emit);
fs.writeFileSync(outPath, `<svg xmlns="http://www.w3.org/2000/svg" width="${DOC.w / 72}in" height="${DOC.h / 72}in" viewBox="0 0 ${DOC.w} ${DOC.h}">\n${out.join("\n")}\n</svg>\n`);
console.log(`mode=${mode} layers=${DOC.layers.map((l) => l.name + (l.locked ? "(locked)" : "") + (l.visible ? "" : "(hidden)")).join(", ")}`);
console.log("built:", JSON.stringify(counts), "coordinateSystem restored:", ctx.app.coordinateSystem);
