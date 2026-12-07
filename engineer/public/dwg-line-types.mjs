export function resolveDwgLineType(database) {
  const key = name => String(name ?? "").toUpperCase();
  const layers = new Map(database.tables.LAYER.entries.map(layer => [key(layer.name), layer.lineType]));
  const types = new Map(database.tables.LTYPE.entries.map(type => [key(type.name), type]));
  const positive = value => Number.isFinite(value) && value > 0 ? value : 1;
  return entity => {
    const explicit = key(entity.lineType);
    const name = explicit && explicit !== "BYLAYER" ? entity.lineType : layers.get(key(entity.layer)) || "Continuous";
    const elements = types.get(key(name))?.pattern || [];
    const simple = elements.every(element => !element.elementTypeFlag && Number.isFinite(element.elementLength));
    return { name, pattern: simple ? elements.map(element => element.elementLength) : [],
      scale: positive(database.header.LTSCALE) * positive(entity.lineTypeScale) };
  };
}

export function withLineTypeDashes(svg, dashes) {
  return svg.replace(/<g id="([a-f0-9]+)"([^>]*)>/gi, (tag, handle, attributes) => {
    const { pattern, scale } = dashes.get(handle.toUpperCase()) || {};
    if (!pattern?.length || !pattern.some(length => length < 0) || pattern[0] <= 0) return tag;
    const dasharray = pattern.map(length => Math.max(Math.abs(length) * scale, 0.001)).join(" ");
    return `<g id="${handle}"${attributes} stroke-dasharray="${dasharray}">`;
  });
}
