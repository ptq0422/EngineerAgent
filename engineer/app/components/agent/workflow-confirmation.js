"use client";

import { useId, useRef, useState } from "react";
import { useAui, useAuiState } from "@assistant-ui/react";
import { useAttachmentBusy } from "../../lib/chat-context";
import Button from "../ui/button";
import IconButton from "../ui/icon-button";
import Icon from "../ui-icon";

export default function WorkflowConfirmation({ id, confirmation, legacy }) {
  const aui = useAui();
  const enabled = useAuiState(state => !state.thread.isRunning && state.thread.messages.at(-1)?.id === id);
  const attachmentBusy = useAttachmentBusy();
  const [submitted, setSubmitted] = useState(false);
  const dialog = useRef(null);
  const heading = useRef(null);
  const titleId = useId();
  const groups = confirmation?.groups ?? [{ family: "cad", title: "AutoCAD 二维图纸", questions: legacy.questions }];
  const questionCount = groups.reduce((total, group) => total + group.questions.length, 0);
  const editable = enabled && !submitted;
  const canSubmit = editable && !attachmentBusy;

  function submit(event) {
    event.preventDefault();
    if (!canSubmit) return;
    const data = new FormData(event.currentTarget);
    const answers = groups.flatMap(({ family, title, questions }) => questions.length ? [{
      title,
      rows: questions.map((row, index) => ({ ...row, value: String(data.get(family + "-" + index) ?? "").trim() })),
    }] : []);
    if (answers.some(group => group.rows.some(row => !row.value))) return;
    const prefix = legacy && !confirmation
      ? ({ create: "新建图纸确认", modify: "修改图纸确认", undetermined: "CAD 任务确认" }[legacy.workflow] || "CAD 任务确认")
      : "工程确认单答复";
    const text = [prefix, ...answers.flatMap(group => [
      group.title,
      ...group.rows.map(row => row.label + "（" + row.prompt + "）：" + row.value),
    ])].join("\n");
    setSubmitted(true);
    dialog.current.close();
    aui.thread().append({ role: "user", content: [{ type: "text", text }] });
  }

  return <>
    <button type="button" className="workflow-confirmation-trigger" aria-haspopup="dialog"
      onClick={() => { dialog.current.showModal(); heading.current.focus(); }}>
      <Icon name="task" />
      <span><strong>工程确认单</strong><small>{groups.map(group => group.title).join(" · ")}</small></span>
      <span>{editable ? `${questionCount} 项待确认` : "查看历史"}</span>
      <Icon name="chevron" />
    </button>
    {confirmation?.notices?.map(notice => <p key={notice} role="status" className="agent-note">{notice}</p>)}
    <dialog className="task-review-dialog" ref={dialog} aria-labelledby={titleId}>
      <form className="task-review-frame" onSubmit={submit}>
        <header className="task-review-header">
          <h2 id={titleId} ref={heading} tabIndex={-1}>工程确认单</h2>
          <IconButton type="button" icon="close" label="关闭确认单" onClick={() => dialog.current.close()} />
        </header>
        <div className="task-review-content workflow-confirmation-content">
          <p>请补齐各工作流的待确认事项。信息核对完整后会创建任务单。</p>
          {groups.map(({ family, title, questions, ready }) => <section key={family}>
            <h3>{title}</h3>
            {questions.length === 0
              ? <p>{ready ? "目前没有需要补充的事项。" : "将在收到答复后继续核对。"}</p>
              : questions.map(({ label, prompt, options = [] }, index) => {
                const field = family + "-" + index;
                const fieldId = titleId + "-" + field;
                return <div className="workflow-confirmation-field" key={field}>
                  <label htmlFor={fieldId}>{label}</label>
                  <small id={fieldId + "-prompt"}>{prompt}</small>
                  <input id={fieldId} name={field} list={options.length ? fieldId + "-options" : undefined}
                    aria-describedby={fieldId + "-prompt"} required pattern={".*\\S.*"} maxLength={500} disabled={!editable} />
                  {options.length > 0 && <datalist id={fieldId + "-options"}>
                    {options.map((option, index) => <option key={index} value={option} />)}
                  </datalist>}
                </div>;
              })}
          </section>)}
        </div>
        <footer className="task-review-footer">
          <Button type="submit" variant="primary" icon="check" disabled={!canSubmit}>
            {editable ? (attachmentBusy ? "等待附件处理" : "提交答复") : "确认单已结束"}
          </Button>
        </footer>
      </form>
    </dialog>
  </>;
}
