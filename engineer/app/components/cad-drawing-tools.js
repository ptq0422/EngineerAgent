"use client";

import { useId } from "react";
import IconButton from "./ui/icon-button";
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
  const id = useId();
  const display = { ...defaultCadDisplay, ...(value || {}) };
  const hiddenCount = items.filter(([key]) => !display[key]).length;
  const counts = {};
  for (const entity of entities || []) {
    const category = cadDisplayCategory(entity);
    if (category) counts[category] = (counts[category] || 0) + 1;
  }
  return <>
    <IconButton size="sm" icon="eye" label={hiddenCount ? `图纸显示选项，已隐藏 ${hiddenCount} 类标注` : "图纸显示选项"}
      className="cad-display-toggle" disabled={disabled} popoverTarget={id}>
      {hiddenCount > 0 && <span className="cad-display-count" aria-hidden="true">{hiddenCount}</span>}
    </IconButton>
    <div id={id} popover="auto" className="cad-display-options" role="group" aria-label="图纸显示选项">
      <div className="display-options-head"><strong>图纸显示</strong>
        <button type="button" disabled={disabled || !hiddenCount} onClick={() => onChange({ ...display, ...defaultCadDisplay })}>全部显示</button>
      </div>
      <div className="cad-palette" role="group" aria-label="图纸配色">
        {["彩色审图","单色阅读"].map((label,i) => <button type="button" key={label}
          aria-pressed={Boolean(display.mono) === Boolean(i)} disabled={disabled}
          onClick={() => onChange({...display, mono: Boolean(i)})}>{label}</button>)}
      </div>
      {items.map(([key, label, icon]) => {
        const count = counts[key] || 0;
        return <label key={key} className="cad-display-option">
          <Icon name={icon} />
          <span>{label}{count > 0 && <small aria-hidden="true">{count}</small>}</span>
          <input type="checkbox" checked={display[key]} disabled={disabled}
            onChange={event => onChange({ ...display, [key]: event.target.checked })} />
        </label>;
      })}
    </div>
  </>;
}
