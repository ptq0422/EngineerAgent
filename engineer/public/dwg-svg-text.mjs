// LibreDWG inserts text directly into XML. Use one-code-unit placeholders so
// escaping neither changes TEXT extents nor interferes with MTEXT formatting.
const markers = { "&": "\u0001", "<": "\u0002", ">": "\u0003" };
const escaped = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" };
const escapedMarkers = Object.fromEntries(Object.entries(markers).map(([char, marker]) => [marker, escaped[char]]));
const invalidXmlChar = /[\u0000-\u0008\u000B\u000C\u000E-\u001F\uD800-\uDFFF\uFFFE\uFFFF]/gu;

function protectText(text, multiline = false) {
  if (typeof text !== "string") return text;
  const clean = text.replace(invalidXmlChar, "").replace(/[&<>]/g, char => markers[char]);
  if (!multiline) return clean;
  return clean.replace(/\\U\+([0-9a-fA-F]{4})/g, (code, hex) => {
    const char = String.fromCharCode(parseInt(hex, 16));
    // The converter decodes these escapes on its way to writing SVG.
    return markers[char] ?? (Object.hasOwn(escapedMarkers, char) ? "" : code);
  });
}

function escapeName(name) {
  return name.replace(invalidXmlChar, "").replace(/[&<>"]/g, char => escaped[char]);
}

function protectEntity(entity) {
  switch (entity.type) {
    case "TEXT":
    case "MTEXT": {
      const text = protectText(entity.text, entity.type === "MTEXT");
      return text === entity.text ? entity : { ...entity, text };
    }
    case "TABLE":
    case "ACAD_TABLE":
      return Array.isArray(entity.cells) ? { ...entity, cells: entity.cells.map(cell =>
        typeof cell?.text === "string" ? { ...cell, text: protectText(cell.text) } : cell) } : entity;
    case "INSERT":
    case "DIMENSION":
      return typeof entity.name === "string" ? { ...entity, name: escapeName(entity.name) } : entity;
    default:
      return entity;
  }
}

export function renderDwgSvg(database, toSvg) {
  const records = database.tables.BLOCK_RECORD;
  const entries = records.entries.map(block => ({ ...block, name: escapeName(block.name), entities: block.entities.map(protectEntity) }));
  const protectedDatabase = { ...database, tables: { ...database.tables, BLOCK_RECORD: { ...records, entries } } };
  return toSvg(protectedDatabase).replace(invalidXmlChar, char => escapedMarkers[char] ?? "");
}
