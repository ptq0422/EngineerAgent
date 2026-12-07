"use client";

import Icon from "./ui-icon";

export const defaultCadDisplay = {
  dimensions: true,
  viewLabels: true,
  titleBlock: true,
  technicalNotes: true,
};

const items = [
  ["dimensions", "尺寸标注", "ruler"],
  ["viewLabels", "视图名称", "layout"],
  ["titleBlock", "标题栏", "file"],
  ["technicalNotes", "技术说明", "note"],
];

const categoryByLayer = new Map([
  ["VIEW_LABEL", "viewLabels"],
  ["TITLE_BLOCK", "titleBlock"],
  ["TECHNICAL_NOTE", "technicalNotes"],
]);

export function cadDisplayCategory(entity) {
  const type = String(entity.type || "");
  if (type === "DIMENSION" || type.includes("Dimension")) return "dimensions";
  const layer = String(entity.layer || "");
  const layerCategory = categoryByLayer.get(layer.toUpperCase());
  if (layerCategory) return layerCategory;
  if (!["TEXT", "MTEXT", "AcDbText", "AcDbMText"].includes(type)) return null;
  const text = String(entity.text || "");
  if (/标题|图签|title|border/iu.test(layer) || /图号|比例|零件名称|标题/u.test(text)) return "titleBlock";
  if (/说明|技术|注释|note/iu.test(layer) || /技术要求|说明|未注|材料|公差|^\s*板厚\s*[：:]|贯穿板厚/u.test(text)) return "technicalNotes";
  if (/视图|主视|俯视|右视|剖视|投影/u.test(layer) || /视图|主视|俯视|右视|剖视|投影/u.test(text)) return "viewLabels";
  return null;
}

export function cadEntityVisible(entity, filters, layer) {
  if (layer && entity.layer !== layer) return false;
  const category = cadDisplayCategory(entity);
  return !category || filters[category] !== false;
}

export default function CadDrawingTools({ value, onChange, entities, disabled }) {
  const display = { ...defaultCadDisplay, ...(value || {}) };
  const counts = {};
  for (const entity of entities || []) {
    const category = cadDisplayCategory(entity);
    if (category) counts[category] = (counts[category] || 0) + 1;
  }
  return <section className="cad-drawing-tools" aria-label="工程图显示筛选">
    <div className="cad-drawing-tools-buttons">
      {items.map(([key, label, icon]) => {
        const count = counts[key] || 0;
        return <button key={key} type="button" className="icon-label" disabled={disabled}
          aria-pressed={display[key]} title={display[key] ? `隐藏${label}` : `显示${label}`}
          onClick={() => onChange({ ...display, [key]: !display[key] })}>
          <Icon name={icon} />{label}{count > 0 && <small> {count}</small>}
        </button>;
      })}
    </div>
    <p className="cad-drawing-tools-status">这些按钮只控制当前预览的显示，不会改变图纸内容。生成图纸时，助手会按需求一次性规划并生成相应内容。</p>
  </section>;
}
