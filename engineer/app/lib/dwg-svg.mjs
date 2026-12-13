const svgNamespace = "http://www.w3.org/2000/svg";
const xlinkNamespace = "http://www.w3.org/1999/xlink";
const tags = new Set("svg defs g use path line circle ellipse rect polyline polygon pattern text tspan".split(" "));
const attributes = new Set(("version viewBox preserveAspectRatio x y x1 y1 x2 y2 cx cy r rx ry width height d points transform " +
  "stroke-width stroke-linecap stroke-linejoin stroke-dasharray fill-rule opacity font-size font-family font-weight " +
  "text-anchor dominant-baseline patternUnits patternTransform data-dwg-highlight").split(" "));
const color = /^(?:[a-z]+|#[a-f\d]{3,8}|rgba?\([\d.,%\s]+\)|var\(--dwg-default-stroke, #242c38\)|var\(--dwg-dimension-color, var\(--dwg-default-stroke, #242c38\)\))$/i;
let previewId = 0;

export function parseDwgSvg(source) {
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
  return root;
}
