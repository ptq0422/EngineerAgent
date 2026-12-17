"use client";

import { useEffect, useMemo, useRef } from "react";
import { useAuiState } from "@assistant-ui/react";
import TutorialCard, { closeTutorialDialog } from "./tutorial-card";
import useTutorialPlacement from "../hooks/use-tutorial-placement";

const steps = ["选择工作区", "选用对话模型", "描述图纸需求", "核对任务单", "查看并下载成果"];
const prompt = "绘制一个 100×60 毫米的矩形，在中心画一个直径 20 毫米的圆，并标注尺寸。";

function taskHint(task, running) {
  switch (task?.status) {
    case "awaiting_input": return "任务还需要补充信息。先查看任务单，再在对话里回答助手的问题。";
    case "awaiting_confirmation": return "打开任务单，核对单位、尺寸和输出文件，再点击任务单里的确认按钮。";
    case "queued":
    case "executing":
    case "verifying": return "任务正在执行或校验。DWG 就绪后，这里会出现预览和下载入口。";
    case "failed":
    case "interrupted": return "这次绘图未完成。打开任务单查看原因和处理记录。";
    case "completed": return "任务已结束。打开任务单查看交付记录。";
    default: return running ? "助手正在整理需求。任务单出现后，可以在这里打开核对。"
      : "发出绘图需求后，任务单会出现在对话和「任务总览」里。助手追问参数时，可在对话中补充。";
  }
}

export default function WorkbenchTutorial({ threadId, threadTasks, folder, folderBusy, folderNote, selection, attachmentBusy,
  settings, onClose, onComplete, onChapters, nextChapter, workspaceRoot, tutorial, moveTutorial }) {
  const { step, startedAt } = tutorial;
  const lastStep = step === steps.length - 1;
  const requestId = useAuiState(state => state.thread.messages.findLast(message =>
    message.role === "user" && message.createdAt?.getTime() >= startedAt)?.id);
  const draft = useAuiState(state => state.thread.composer.text);
  const running = useAuiState(state => state.thread.isRunning);
  const guide = useRef(null);
  const task = requestId ? threadTasks.tasks.find(item => item.kind === "create"
    && item.status !== "superseded" && Date.parse(item.createdAt) >= startedAt) : null;
  const result = task?.status === "completed" && task.result?.cadId ? task.result : null;
  const previousRequest = useRef(requestId);
  const previousResult = useRef(result?.cadId);
  useEffect(() => {
    if (step === 2 && requestId && requestId !== previousRequest.current) moveTutorial(threadId, 2, 3);
    if (step === 3 && result?.cadId && result.cadId !== previousResult.current) moveTutorial(threadId, 3, 4);
    previousRequest.current = requestId;
    previousResult.current = result?.cadId;
  }, [step, requestId, result?.cadId, moveTutorial, threadId]);

  const canSend = Boolean(draft.trim() && selection && !folderBusy && !attachmentBusy && !running);
  const { targets, dialogTargets } = useMemo(() => {
    const target = key => `[data-tutorial-target="${key}"]`;
    const taskSelector = task && `[data-tutorial-task="${CSS.escape(task.id)}"]`;
    const artifact = result && `[data-tutorial-artifact="${CSS.escape(result.cadId)}"]`;
    switch (step) {
      case 0: return { targets: [target("workspace"), target("files-toggle")], dialogTargets: [target("workspace")] };
      case 1: return { targets: selection ? [target("model"), target("chat-toggle"), target("connect")] : [target("connect")],
        dialogTargets: [target("connection-fields")] };
      case 2: return { targets: [target(canSend ? "send" : "input"), target("chat-toggle")], dialogTargets: [] };
      case 3: return { targets: [taskSelector && "button" + taskSelector, target("task-overview"), target("chat-toggle")].filter(Boolean),
        dialogTargets: taskSelector ? ["dialog" + taskSelector + " " + target("task-confirm"),
          "dialog" + taskSelector + " " + target("task-content")] : [] };
      default: return { targets: [artifact, target("task-results-tab"), target("task-overview"), target("chat-toggle")].filter(Boolean),
        dialogTargets: [target("acceptance-drawing"), target("task-content")] };
    }
  }, [step, Boolean(selection), canSend, task?.id, result?.cadId]);
  const placement = useTutorialPlacement(workspaceRoot, guide, targets, dialogTargets);

  function navigate(next) {
    if (closeTutorialDialog(placement?.slot)) moveTutorial(threadId, step, next);
  }

  let description;
  if (step === 0) {
    description = folder ? "工作区已就绪。可在「工程文件」中更换目录，也可以直接进入下一步。"
      : "在「工程文件」中选择目录。如果沿用默认保存位置，直接点「下一步」。";
  } else if (step === 1) {
    description = placement?.slot?.closest(".settings-dialog") ? "填写模型地址、名称和密钥，然后保存配置。"
      : selection ? "点击输入框下方的模型按钮，可切换模型和可用的推理强度。" : settings.presetsLoading
      ? "正在读取可用模型。"
      : "在「模型接入」中添加模型配置，保存后即可在对话中使用。";
  } else if (step === 2) {
    description = attachmentBusy ? "附件正在处理，完成后就可以发送这条消息。"
      : canSend ? "核对输入框里的需求，准备好后可以点击「发送」。"
      : "在输入框里描述要画的图，写清尺寸。可以参考下面的示例。";
  } else if (step === 3) {
    description = task?.status === "awaiting_confirmation" && placement?.slot?.closest(".engineering-review-dialog")
      ? "核对单位、尺寸和输出文件。准备好后，在任务单里确认执行。"
      : taskHint(task, running);
  } else {
    description = result ? "可在成果卡上打开图纸并下载 DWG。"
      : "生成的 DWG 会出现在对话的成果卡里，也可以从「任务总览」的「成果」查看。";
  }

  return <TutorialCard placement={placement} cardRef={guide} label="第一张图纸" title={steps[step]}
    description={description} progress={{ current: step + 1, total: steps.length }}
    onClose={onClose} onChapters={!placement?.slot ? onChapters : undefined}
    onPrevious={step > 0 ? () => navigate(step - 1) : undefined}
    onNext={!lastStep ? () => navigate(step + 1) : undefined}
    onComplete={lastStep ? onComplete : undefined} nextChapter={lastStep ? nextChapter : undefined}>
    {step === 0 && folderNote && !folder && <p role="status">{folderNote}</p>}
    {step === 2 && <p className="workbench-tutorial-example">{prompt}</p>}
    {step === 3 && threadTasks.error && <p role="status">{threadTasks.error}</p>}
  </TutorialCard>;
}
