// Keep short measurements together while preserving text copied from a reply.
// Run after Markdown parsing, leaving code, links and formula blocks untouched.
const measurement = /(?<![A-Za-z0-9_.])(?:[Ø⌀Φφ±+-]?\d{1,7}(?:\.\d{1,6})?)[ \t]*(?:mm[²³]?|cm[²³]?|µm|μm|kg|kN|MPa|kPa|N·m|rpm|毫米|厘米|微米|米|度|°)(?![A-Za-z0-9])/gu;

export function measurementParts(text) {
  const parts = [];
  let index = 0;
  for (const match of text.matchAll(measurement)) {
    if (index < match.index) parts.push(text.slice(index, match.index));
    parts.push({value:match[0]});
    index = match.index + match[0].length;
  }
  if (index < text.length) parts.push(text.slice(index));
  return parts;
}

export function keepMeasurements() {
  function visit(node) {
    if (!node.children || ["a","pre","code","math","svg"].includes(node.tagName)) return;
    node.children = node.children.flatMap(child => {
      if (child.type !== "text") { visit(child); return [child]; }
      return measurementParts(child.value).map(part => typeof part === "string"
        ? {type:"text",value:part}
        : {type:"element",tagName:"span",properties:{className:["engineering-measure"]},
          children:[{type:"text",value:part.value}]});
    });
  }
  return visit;
}
