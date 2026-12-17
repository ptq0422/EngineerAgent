import { useId, useRef } from "react";
import Icon from "../ui-icon";
import { modelChoices, reasoningLabels, reasoningOptions } from "../../lib/model-choices";

function PickerOption({ name, value, label, selected, onChange }) {
  return <label className="composer-model-option">
    <input type="radio" name={name} value={value} checked={selected} onChange={() => onChange(value)} />
    <span title={label}>{label}</span>
    {selected && <Icon name="check" />}
  </label>;
}

export default function ModelPicker({ settings, selection, setSelection, reasoningEffort, setReasoningEffort, disabled }) {
  const id = useId();
  const popover = useRef(null);
  const choices = modelChoices(settings);
  const model = choices.find(item => item.value === selection);
  const options = reasoningOptions(settings, selection);
  const modelLabel = model?.name ?? (settings.presetsLoading ? "正在读取模型…" : "暂无可用模型");
  const effortLabel = options.length ? reasoningLabels.get(reasoningEffort) : undefined;

  function positionFallback(event) {
    if (CSS.supports("position-area: top span-right") || !popover.current) return;
    const { top, left } = event.currentTarget.getBoundingClientRect();
    popover.current.style.setProperty("--model-menu-left", `${left}px`);
    popover.current.style.setProperty("--model-menu-bottom", `${window.innerHeight - top + 8}px`);
  }

  return <div className="composer-model">
    <button type="button" className="composer-model-trigger" data-tutorial-target="model" popoverTarget={id}
      aria-label={`对话模型：${modelLabel}${effortLabel ? `，推理强度：${effortLabel}` : ""}`}
      title={effortLabel ? `${modelLabel} · 推理强度：${effortLabel}` : modelLabel}
      disabled={disabled || !model} onClick={positionFallback}>
      <span className="composer-model-name">{modelLabel}</span>
      {effortLabel && <span className="composer-model-effort">{effortLabel}</span>}
      <Icon name="down" />
    </button>
    {!disabled && model && <div id={id} ref={popover} popover="auto" className="composer-model-popover">
      <fieldset className="composer-model-group">
        <legend>模型</legend>
        <div className="composer-model-list">
          {choices.map(({ value, name }) => <PickerOption key={value} name={`${id}-model`} value={value}
            label={name} selected={value === selection} onChange={setSelection} />)}
        </div>
      </fieldset>
      <fieldset className="composer-model-group composer-model-reasoning">
        <legend>推理强度</legend>
        {options.length ? ["", ...options].map(value => <PickerOption key={value} name={`${id}-effort`} value={value}
          label={reasoningLabels.get(value)} selected={value === reasoningEffort} onChange={setReasoningEffort} />)
          : <p>当前模型由接入配置决定推理强度。</p>}
      </fieldset>
    </div>}
  </div>;
}
