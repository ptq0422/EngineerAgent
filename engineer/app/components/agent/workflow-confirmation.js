"use client";

import { useId, useRef, useState } from "react";
import { useAui, useAuiState } from "@assistant-ui/react";
import { useAttachmentBusy } from "../../lib/chat-context";
import Button from "../ui/button";
import IconButton from "../ui/icon-button";
import Icon from "../ui-icon";
import Badge from "../ui/badge";

export default function WorkflowConfirmation({ id, confirmation, legacy }) {
  const aui = useAui();
  const enabled = useAuiState(state => !state.thread.isRunning && state.thread.messages.at(-1)?.id === id);
  const attachmentBusy = useAttachmentBusy();
  const [submitted, setSubmitted] = useState(false);
  const [answered, setAnswered] = useState(0);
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
      <span className="workflow-trigger-icon"><Icon name="task" /></span>
      <span><strong>工程确认单</strong><small>{groups.map(group => group.title).join(" · ")}</small></span>
      <Badge tone={editable ? "warning" : "neutral"}>{!editable ? "查看历史" :
        answered === questionCount ? "待提交" : `${questionCount - answered} 项待填写`}</Badge>
      <Icon name="chevron" />
    </button>
    {confirmation?.notices?.map(notice => <p key={notice} role="status" className="agent-note">{notice}</p>)}
    <dialog className="task-review-dialog workflow-dialog" ref={dialog} aria-labelledby={titleId}>
      <form className="task-review-frame" onSubmit={submit} onInput={event => {
        setAnswered([...new FormData(event.currentTarget).values()].filter(value => String(value).trim()).length);
      }}>
        <header className="task-review-header">
          <div>
            <span className="task-review-context">{editable ? "补充工程参数" : "历史记录"}</span>
            <h2 id={titleId} ref={heading} tabIndex={-1}>工程确认单</h2>
          </div>
          {editable && <span className="workflow-count" role="status">已填写 {answered} / {questionCount}</span>}
          <IconButton type="button" icon="close" label="关闭确认单" onClick={() => dialog.current.close()} />
        </header>
        <div className="task-review-content workflow-confirmation-content">
          <p>{editable ? "请补充以下信息，核对后将创建任务单。" : "此确认单已结束，请在后续对话中查看答复。"}</p>
          {groups.map(({ family, title, questions, ready }) => <section key={family}>
            <h3>{title}</h3>
            {questions.length === 0
              ? <p>{ready ? "目前没有需要补充的事项。" : "将在收到答复后继续核对。"}</p>
              : questions.map(({ label, prompt, options = [] }, index) => {
                const field = family + "-" + index;
                const fieldId = titleId + "-" + field;
                return <div className="workflow-confirmation-field" key={field}>
                  <label htmlFor={fieldId}><span aria-hidden="true">{index + 1}</span>{label}</label>
                  <small id={fieldId + "-prompt"}>{prompt}</small>
                  <input id={fieldId} name={field} placeholder={editable ? options.length ? "选择或输入答案" : "输入答案" : undefined} list={options.length ? fieldId + "-options" : undefined}
                    aria-describedby={fieldId + "-prompt"} required pattern={".*\\S.*"} maxLength={500} disabled={!editable} />
                  {options.length > 0 && <datalist id={fieldId + "-options"}>
                    {options.map((option, index) => <option key={index} value={option} />)}
                  </datalist>}
                </div>;
              })}
          </section>)}
        </div>
        <footer className="task-review-footer">
          <Button variant="ghost" onClick={() => dialog.current.close()}>{editable ? "稍后填写" : "关闭"}</Button>
          {editable && <Button type="submit" variant="primary" icon="check" disabled={!canSubmit}>
            {attachmentBusy ? "等待附件处理" : "提交答复"}
          </Button>}
        </footer>
      </form>
    </dialog>
  </>;
}
