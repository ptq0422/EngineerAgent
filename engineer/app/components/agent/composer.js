"use client";

import { useId, useRef } from "react";
import { ComposerPrimitive } from "@assistant-ui/react";
import Icon from "../ui-icon";
import IconButton from "../ui/icon-button";
import { ReferenceChip, referenceKey } from "../reference-chip";
import { useAttachmentBusy } from "../../lib/chat-context";
import ContextMeter from "./context-meter";
import ModelPicker from "./model-picker";

const attachments = ".dwg,.pdf,.docx,.xlsx,.txt,.md,.csv,.tsv,.json,.xml,.yaml,.yml,.toml,.ini,.log,.html,.css,.svg,.js,.jsx,.ts,.tsx,.py,.sql,.dxf,.png,.jpg,.jpeg,.webp,.gif,.bmp,.avif";

export function StopRunButton({ stopping, onStop }) {
  return <button type="button" className="ui-button ui-button--primary composer-stop" disabled={stopping}
    aria-label={stopping ? "正在停止" : "停止"} title="停止当前对话的运行和任务" onClick={onStop}>
    {stopping ? <span className="progress-spinner" aria-hidden="true" /> : <span className="composer-stop-square" aria-hidden="true" />}
  </button>;
}

// 输入区：多行输入 + 附件 + 模型 + 联网搜索 + 模型校核 + 发送/停止，固定在对话底部。
export default function Composer({ selection, setSelection, settings, reasoningEffort, setReasoningEffort, visible, folderBusy, running, references, removeReference,
  attachmentError, onAttach, modelCheck, onModelCheckChange, webSearch, setWebSearch, contextUsage, canStop, stopping, onStop }) {
  const fileInput = useRef(null);
  const attachmentStatusId = useId();
  const attachmentBusy = useAttachmentBusy();
  const hasModel = Boolean(selection);
  const inputDisabled = folderBusy || !hasModel;
  const sendDisabled = inputDisabled || attachmentBusy || stopping;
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

    <input ref={fileInput} hidden type="file" multiple accept={attachments} disabled={attachDisabled}
      aria-label="添加附件" onChange={event => {
        const files = Array.from(event.currentTarget.files ?? []);
        if (files.length) void onAttach(files);
        event.currentTarget.value = "";
      }} />

    <ComposerPrimitive.Input className="composer-input" data-tutorial-target="input" aria-label="消息" minRows={1} maxRows={8}
      disabled={inputDisabled} submitMode={attachmentBusy || stopping ? "none" : undefined}
      aria-describedby={attachmentBusy ? attachmentStatusId : undefined}
      placeholder={hasModel ? "提问、查资料，或描述要完成的工程任务…" : settings.presetsLoading ? "正在读取模型…" : "请先在「模型接入」中配置模型"} />

    <div className="composer-actions">
      <div className="composer-tools">
        <IconButton icon={attachmentBusy ? <span className="progress-spinner" aria-hidden="true" /> : "plus"}
          label="添加附件" title="添加图纸或资料" disabled={attachDisabled}
          onClick={() => fileInput.current?.click()} />
        <ModelPicker settings={settings} selection={selection} setSelection={setSelection}
          reasoningEffort={reasoningEffort} setReasoningEffort={setReasoningEffort} disabled={running || !visible} />
        <IconButton icon="web" label="联网搜索" aria-pressed={webSearch} disabled={running}
          title={webSearch ? "联网搜索已开启，按需搜索" : "开启后按需联网搜索"}
          onClick={() => setWebSearch(enabled => !enabled)} />
        <button type="button" className="composer-check" role="switch" aria-checked={modelCheck}
          title={modelCheck ? "已开启，SolidWorks 模型交付后自动校核。点击关闭" : "额外校核 SolidWorks 成品。关闭时仍会进行建模前需求分析和建模验收"}
          disabled={running} onClick={() => onModelCheckChange(!modelCheck)}>
          <span aria-hidden="true" />模型校核
        </button>
      </div>
      <div className="composer-send-group">
        <ContextMeter usage={contextUsage} />
        {!running && !stopping && <ComposerPrimitive.Send className="ui-button ui-button--primary composer-send" title="发送" aria-label="发送" data-tutorial-target="send" disabled={sendDisabled} aria-describedby={attachmentBusy ? attachmentStatusId : undefined}><Icon name="arrowUp" /></ComposerPrimitive.Send>}
        {canStop && <StopRunButton stopping={stopping} onStop={onStop} />}
      </div>
    </div>
  </ComposerPrimitive.Root>;
}
