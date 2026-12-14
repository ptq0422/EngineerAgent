"use client";

import { useRef } from "react";
import { ComposerPrimitive, useAuiState } from "@assistant-ui/react";
import Icon from "../ui-icon";
import IconButton from "../ui/icon-button";
import { ReferenceChip, referenceKey } from "../reference-chip";
import { modelChoices } from "../../lib/model-choices";
import ContextMeter from "./context-meter";

const attachments = ".dwg,.pdf,.docx,.xlsx,.txt,.md,.csv,.tsv,.json,.xml,.yaml,.yml,.toml,.ini,.log,.html,.css,.svg,.js,.jsx,.ts,.tsx,.py,.sql,.dxf,.png,.jpg,.jpeg,.webp,.gif,.bmp,.avif";

// 输入区：多行输入 + 附件 + 模型 + 联网搜索 + 发送/停止，固定在对话底部。
export default function Composer({ selection, setSelection, settings, folderBusy, running, references, removeReference,
  attachmentBusy, attachmentError, onAttach, webSearch, setWebSearch, threadId, contextUsage, onCompactChange }) {
  const fileInput = useRef(null);
  const hasModel = Boolean(selection);
  const disabled = folderBusy || !hasModel;
  const attachmentRunning = useAuiState(state => state.thread.isRunning);

  return <ComposerPrimitive.Root className="composer">
    {references.length > 0 && <div className="reference-list composer-references" aria-label="待发送引用">
      {references.map(reference => <ReferenceChip key={referenceKey(reference)} reference={reference}
        onRemove={running ? undefined : () => removeReference(reference)} />)}
    </div>}
    {attachmentError && <p className="composer-attachment-error" role="alert">{attachmentError}</p>}

    <input ref={fileInput} className="composer-file-input" type="file" multiple accept={attachments}
      aria-label="添加附件" onChange={event => {
        const files = Array.from(event.currentTarget.files ?? []);
        if (files.length) void onAttach(files);
        event.currentTarget.value = "";
      }} />

    <ComposerPrimitive.Input className="composer-input" aria-label="消息" minRows={2} maxRows={8}
      disabled={disabled} placeholder="描述你的工程需求，可换行补充尺寸、材料和目标图元…" />

    <div className="composer-actions">
      <div className="composer-tools">
        <IconButton icon={attachmentBusy ? <span className="progress-spinner" aria-hidden="true" /> : "clip"}
          label="添加附件" title="添加图纸或资料" disabled={running || folderBusy || attachmentBusy}
          onClick={() => fileInput.current?.click()} />
        <label className="composer-model">
          <select aria-label="对话模型" value={selection} disabled={running || !hasModel}
            onChange={event => setSelection(event.target.value)}>
            {!hasModel && <option value="">{settings.presetsLoading ? "正在读取模型…" : "暂无可用模型"}</option>}
            {modelChoices(settings).map(({ value, name }) => <option key={value} value={value}>{name}</option>)}
          </select>
        </label>
        <IconButton icon="web" label="联网搜索" aria-pressed={webSearch} disabled={running}
          title={webSearch ? "联网搜索已开启，按需搜索" : "开启后按需联网搜索"}
          onClick={() => setWebSearch(enabled => !enabled)} />
      </div>
      <div className="composer-send-group">
        <ContextMeter threadId={threadId} usage={contextUsage} onChange={onCompactChange} />
        {attachmentRunning
          ? <ComposerPrimitive.Cancel className="ui-button ui-button--primary composer-send"><Icon name="stop" />停止</ComposerPrimitive.Cancel>
          : <ComposerPrimitive.Send className="ui-button ui-button--primary composer-send" disabled={disabled || undefined}><Icon name="check" />发送</ComposerPrimitive.Send>}
      </div>
    </div>
  </ComposerPrimitive.Root>;
}
