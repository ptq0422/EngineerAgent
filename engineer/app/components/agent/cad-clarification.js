"use client";

import { useAui, useAuiState } from "@assistant-ui/react";
import Button from "../ui/button";

const workflowTitles = { create: "新建图纸", modify: "修改图纸", undetermined: "CAD 任务" };

// CAD 待确认事项表。提交后作为一条用户消息回到对话，由助手重新核对。
export default function CadClarification({ id, clarification }) {
  const aui = useAui();
  const enabled = useAuiState(state => !state.thread.isRunning && state.thread.messages.at(-1)?.id === id);
  const { workflow, questions } = clarification;
  const title = workflowTitles[workflow];
  return <form className="cad-clarification" onSubmit={event => {
    event.preventDefault();
    if (!enabled) return;
    const data = new FormData(event.currentTarget);
    const values = questions.map((_, index) => String(data.get(`answer-${index}`) ?? "").trim());
    if (values.some(value => !value)) return;
    const text = `${title}确认\n` + questions.map((row, index) =>
      `${row.label}（${row.prompt}）：${values[index]}`).join("\n");
    aui.thread().append({ role: "user", content: [{ type: "text", text }] });
  }}>
    <p className="clarification-note">请补充下列信息。提交后助手会重新核对，信息完整后继续执行。</p>
    <div className="confirmation-scroll"><table>
      <caption>{title}待确认</caption>
      <thead><tr><th scope="col">事项</th><th scope="col">答复</th></tr></thead>
      <tbody>{questions.map(({ label, prompt, options }, index) => {
        const field = `${id}-cad-answer-${index}`;
        return <tr key={field}>
          <th scope="row"><label htmlFor={field}>{label}</label><small id={`${field}-prompt`}>{prompt}</small></th>
          <td><input id={field} name={`answer-${index}`} list={options.length ? `${field}-options` : undefined}
            aria-describedby={`${field}-prompt`} required pattern={".*\\S.*"} maxLength={500} disabled={!enabled} />
            {options.length > 0 && <datalist id={`${field}-options`}>
              {options.map((option, index) => <option key={index} value={option} />)}
            </datalist>}
          </td>
        </tr>;
      })}</tbody>
    </table></div>
    <Button type="submit" variant="primary" icon="check" disabled={!enabled}>{enabled ? "确认并继续" : "此确认表已结束，请在对话中补充"}</Button>
  </form>;
}
