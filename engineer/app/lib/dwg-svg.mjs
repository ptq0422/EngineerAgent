const svgNamespace = "http://www.w3.org/2000/svg";
const xlinkNamespace = "http://www.w3.org/1999/xlink";
const tags = new Set("svg defs g use path line circle ellipse rect polyline polygon pattern text tspan".split(" "));
const attributes = new Set(("version viewBox preserveAspectRatio x y x1 y1 x2 y2 cx cy r rx ry width height d points transform " +
  "stroke-width stroke-linecap stroke-linejoin stroke-dasharray fill-rule opacity font-size font-family font-weight " +
  "text-anchor dominant-baseline patternUnits patternTransform data-dwg-highlight").split(" "));
const color = /^(?:[a-z]+|#[a-f\d]{3,8}|rgba?\([\d.,%\s]+\)|var\(--dwg-default-stroke, #242c38\)|var\(--dwg-dimension-color, var\(--dwg-default-stroke, #242c38\)\))$/i;
let previewId = 0;

// Preserve the converter's resolved colour, reducing very bright inks on paper.
const inks = ["#bd3339", "#886800", "#14754b", "#006d75", "#3257bc", "#973b94"];
export function paperInk(value) {
  if (value === "#007e87") return inks[3];
  const match = /^rgb\((\d+),\s*(\d+),\s*(\d+)\)$/i.exec(value);
  if (!match) return /^#[a-f0-9]{6}$/i.test(value) ? value : "var(--dwg-default-stroke)";
  const rgb = match.slice(1).map(Number);
  const aci = ["255,0,0","255,255,0","0,255,0","0,255,255","0,0,255","255,0,255"].indexOf(rgb.join());
  if (aci >= 0) return inks[aci];
  if (rgb.every(n => n === rgb[0]) && [0,255].includes(rgb[0])) return "var(--dwg-default-stroke)";
  const factor = Math.min(1, 114 / (rgb[0]*.213 + rgb[1]*.715 + rgb[2]*.072));
  return "rgb(" + rgb.map(n => Math.round(n * factor)).join(",") + ")";
}

export function parseDwgSvg(source, entities = [], inherited = {}, weights = new Map()) {
  if (typeof source !== "string" || source.includes("<!DOCTYPE")) return null;
  const document = new DOMParser().parseFromString(source, "image/svg+xml");
  const root = document.documentElement;
  if (root?.localName !== "svg" || root.namespaceURI !== svgNamespace || document.querySelector("parsererror")) return null;

  const nodes = [root];
  const blockIds = new Map();
  const patternIds = new Map();
  const prefix = `dwg-preview-${++previewId}-`;
  for (const node of nodes) {
    for (const child of Array.from(node.childNodes)) {
      if (child.namespaceURI === svgNamespace && tags.has(child.localName)) nodes.push(child);
      else if (![3, 4].includes(child.nodeType) || !["text", "tspan"].includes(node.localName)) child.remove();
    }
    const id = node.getAttribute("id");
    if (!id || node.parentElement?.localName !== "defs") continue;
    if (node.localName === "g" && !blockIds.has(id)) blockIds.set(id, `${prefix}block-${blockIds.size}`);
    if (node.localName === "pattern" && !patternIds.has(id)) patternIds.set(id, `${prefix}pattern-${patternIds.size}`);
  }

  for (const node of nodes) {
    const id = node.getAttribute("id");
    const href = node.getAttribute("href") ?? node.getAttributeNS(xlinkNamespace, "href");
    for (const attribute of Array.from(node.attributes)) {
      const { name, value } = attribute;
      if (!attribute.namespaceURI && attributes.has(name)) continue;
      if (!attribute.namespaceURI && (name === "fill" || name === "stroke")) {
        if (color.test(value)) continue;
        const pattern = patternIds.get(/^url\(#([^()]+)\)$/.exec(value)?.[1]);
        if (pattern) {
          node.setAttribute(name, `url(#${pattern})`);
          continue;
        }
      }
      if (!attribute.namespaceURI && name === "style") {
        const dimensionColor = /^--dwg-dimension-color:(.+)$/.exec(value)?.[1];
        if (dimensionColor && color.test(dimensionColor)) continue;
      }
      node.removeAttributeNode(attribute);
    }
    if (node.parentElement?.localName === "defs") {
      const definition = node.localName === "g" ? blockIds.get(id) : patternIds.get(id);
      if (definition && (node.localName === "g" || node.localName === "pattern")) node.setAttribute("id", definition);
    }
    if (node.localName === "g" && /^[a-f\d]+$/i.test(id ?? "")) node.setAttribute("data-dwg-handle", id);
    if (node.localName === "use" && href?.startsWith("#")) {
      const block = blockIds.get(href.slice(1));
      if (block) node.setAttribute("href", `#${block}`);
    }
  }
  const inserts = new Map(entities.filter(e => e.type === "INSERT").map(e => [e.handle, e]));
  for (const group of root.querySelectorAll("g[data-dwg-handle]")) {
    const id = group.dataset.dwgHandle;
    const sourceInk = [group.getAttribute("stroke"), group.getAttribute("fill")]
      .find(value => value && value !== "none" && !value.startsWith("url("));
    const inherit = group.closest("defs") && inherited[id];
    if (inherit === "layer") group.style.color = "var(--insert-layer, inherit)";
    else if (!inherit && sourceInk && !sourceInk.includes("--dwg-dimension-color")) group.style.color = paperInk(sourceInk);
    const insert = inserts.get(id);
    if (insert) group.style.setProperty("--insert-layer", inks[insert.layerColor - 1] ||
      (insert.colorIndex === 256 ? paperInk(sourceInk || "") : "var(--dwg-default-stroke)"));
    for (const attr of ["stroke","fill"]) {
      const paint = group.getAttribute(attr);
      if (paint && paint !== "none" && !paint.startsWith("url(")) group.setAttribute(attr,"currentColor");
    }
  }
  stabilizeBlockStrokes(root, blockIds, entities, weights);
  return root;
}

// A non-scaling SVG stroke is in CSS pixels. Use the original hundredths of
// a millimetre, not the model-space width computed for the sheet viewBox.
export function blockStrokePixels(weight) {
  return Number.isFinite(weight) ? Math.min(3, Math.max(1, weight * 96 / 2540)) : 1;
}

export function stabilizeBlockStrokes(root, blockIds, entities, weights = new Map()) {
  // SVG <use> scales inherited strokes along with the block coordinates.
  // CAD lineweights are independent of insert scale (including unit conversion).
  // Apply the effect after sanitizing, on the actual geometry, not on <use>.
  const inserts = entities.filter(e => e.type === "INSERT");
  if (!inserts.length) return;
  const pending = inserts.map(e => blockIds.get(e.name || e.blockName));
  const handles = new Set(inserts.map(e => e.handle));
  for (const group of root.querySelectorAll("g[data-dwg-handle]")) {
    const handle = group.dataset.dwgHandle;
    if (handles.has(handle) && !group.closest("defs")) {
      group.setAttribute("stroke-width", String(blockStrokePixels(weights.get(handle.toUpperCase()))));
    }
  }
  const visited = new Set();
  while (pending.length) {
    const id = pending.pop();
    if (!id || visited.has(id)) continue;
    visited.add(id);
    const block = root.getElementById(id);
    if (!block) continue;
    // Leave BYBLOCK and layer-0 members without explicit weights so each
    // instance inherits its own insertion layer's screen stroke.
    for (const group of block.querySelectorAll("g[data-dwg-handle]")) {
      const weight = weights.get(group.dataset.dwgHandle.toUpperCase());
      if (weight !== undefined) group.setAttribute("stroke-width", String(blockStrokePixels(weight)));
    }
    for (const use of block.querySelectorAll("use[href]")) pending.push(use.getAttribute("href").slice(1));
    for (const shape of block.querySelectorAll("line,path,circle,ellipse,rect,polyline,polygon")) {
      shape.setAttribute("vector-effect", "non-scaling-stroke");
    }
  }
}
