"use client";

import { useId, useRef } from "react";
import { ComposerPrimitive } from "@assistant-ui/react";
import Icon from "../ui-icon";
import IconButton from "../ui/icon-button";
import { ReferenceChip, referenceKey } from "../reference-chip";
import { useAttachmentBusy } from "../../lib/chat-context";
import { modelChoices } from "../../lib/model-choices";
import ContextMeter from "./context-meter";

const attachments = ".dwg,.pdf,.docx,.xlsx,.txt,.md,.csv,.tsv,.json,.xml,.yaml,.yml,.toml,.ini,.log,.html,.css,.svg,.js,.jsx,.ts,.tsx,.py,.sql,.dxf,.png,.jpg,.jpeg,.webp,.gif,.bmp,.avif";

// 输入区：多行输入 + 附件 + 模型 + 联网搜索 + 发送/停止，固定在对话底部。
export default function Composer({ selection, setSelection, settings, folderBusy, running, references, removeReference,
  attachmentError, onAttach, webSearch, setWebSearch, threadId, contextUsage, onCompactChange }) {
  const fileInput = useRef(null);
  const attachmentStatusId = useId();
  const attachmentBusy = useAttachmentBusy();
  const hasModel = Boolean(selection);
  const inputDisabled = folderBusy || !hasModel;
  const sendDisabled = inputDisabled || attachmentBusy;
  const attachDisabled = running || folderBusy || attachmentBusy;

  return <ComposerPrimitive.Root className="composer" data-tutorial-protect
    onSubmit={event => { if (sendDisabled) event.preventDefault(); }}>
    {references.length > 0 && <div className="reference-list composer-references" aria-label="待发送引用" data-tutorial-target="draft-references">
      {references.map(reference => <ReferenceChip key={referenceKey(reference)} reference={reference}
        onRemove={running ? undefined : () => removeReference(reference)} />)}
    </div>}
    <p id={attachmentStatusId} className="composer-attachment-status" role="status">
      {attachmentBusy && "正在处理附件，完成后可发送。"}
    </p>
    {!attachmentBusy && attachmentError && <p className="composer-attachment-error" role="alert">{attachmentError}</p>}

    <input ref={fileInput} className="composer-file-input" type="file" multiple accept={attachments} disabled={attachDisabled}
      aria-label="添加附件" onChange={event => {
        const files = Array.from(event.currentTarget.files ?? []);
        if (files.length) void onAttach(files);
        event.currentTarget.value = "";
      }} />

    <ComposerPrimitive.Input className="composer-input" data-tutorial-target="input" aria-label="消息" minRows={1} maxRows={8}
      disabled={inputDisabled} submitMode={attachmentBusy ? "none" : undefined}
      aria-describedby={attachmentBusy ? attachmentStatusId : undefined} placeholder="描述你要画的图，或说明要修改的位置…" />

    <div className="composer-actions">
      <div className="composer-tools">
        <IconButton icon={attachmentBusy ? <span className="progress-spinner" aria-hidden="true" /> : "clip"}
          label="添加附件" title="添加图纸或资料" disabled={attachDisabled}
          onClick={() => fileInput.current?.click()} />
        <label className="composer-model">
          <select data-tutorial-target="model" aria-label="对话模型" value={selection} disabled={running || !hasModel}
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
        {running
          ? <ComposerPrimitive.Cancel className="ui-button ui-button--primary composer-send"><Icon name="stop" />停止</ComposerPrimitive.Cancel>
          : <ComposerPrimitive.Send className="ui-button ui-button--primary composer-send" data-tutorial-target="send" disabled={sendDisabled} aria-describedby={attachmentBusy ? attachmentStatusId : undefined}><Icon name="check" />发送</ComposerPrimitive.Send>}
      </div>
    </div>
  </ComposerPrimitive.Root>;
}
