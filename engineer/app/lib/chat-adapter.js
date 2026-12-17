import { cadAttachmentIds, messageWithReferences } from "./cad-attachments.mjs";
// 聊天运行时适配器：把一次对话请求（含工作区上下文、附件、流式增量）收敛成一个生成器。
// 纯逻辑，不持有状态，所有状态与副作用由调用方通过参数注入。
import { fileReference } from "../components/reference-chip";
import { inputLimit, isVisualFile, usableContext } from "./workspace-files";
import { readContext } from "./local-workspace";
import { streamLines } from "./stream-lines";
import { modelChoices } from "./model-choices";

function waitForRetry(delay, signal) {
  return new Promise(resolve => {
    const finish = () => {
      clearTimeout(timer);
      signal.removeEventListener("abort", finish);
      resolve();
    };
    const timer = setTimeout(finish, delay);
    signal.addEventListener("abort", finish, { once: true });
    if (signal.aborted) finish();
  });
}

export function createChatAdapter({
  threadId, selection, settings, reasoningEffort, references, attachments, folder, picked, resolveFile,
  onDraftSend,
  bindingId, projectBindingId, projectDescription, cadTemplate, activeDwg, webSearch, setContextUsage,
  clearAll, setRun, setActive, setLocal,
  setGeneratedCad, setGeneratedName, rememberDwg, loadFolder,
}) {
  return {
    async *run({ messages, abortSignal }) {
      const id = crypto.randomUUID();
      const [mode, profileId] = selection.split(":");
      const model = modelChoices(settings).find(item => item.value === selection)?.name;
      const userMessage = messages.findLast(message => message.role === "user");
      const userMessageId = userMessage?.id;
      if (userMessage) onDraftSend?.(threadId, userMessage);
      const attachmentIds = cadAttachmentIds(messages, attachments);
      let events = [];
      const inputReferences = references.map(({ content, ...reference }) => reference);
      const initial = { id, model, userMessageId, inputReferences, status: "running",
        startedAt: Date.now(), phase: "准备本轮请求", events: [] };
      setRun(initial);
      function updateRun(fields) {
        setRun(current => current?.id === id ? { ...current, ...fields } : current);
      }

      function finish(status) {
        updateRun({ status, events });
        return { ...initial, status, events };
      }

      try {
        let context = [];
        if (mode !== "demo" && folder && picked.length) {
          updateRun({ phase: "读取工作区资料" });
          try { context = await readContext(picked.map(resolveFile).filter(Boolean), abortSignal); }
          catch (error) {
            if (abortSignal.aborted) return;
            const reason = error instanceof Error && error.message ? error.message : "无法读取所选文件，请刷新工作区列表。";
            const text = reason + "\n\n附件和引用已保留，可以重新发送。";
            yield { content: [{ type: "text", text }], metadata: { custom: { inputReferences, activity: await finish("failed") } } };
            return;
          }
        }
        const attachmentContext = attachments.filter(file => file.content).map(({ path, content }) => ({ path, content }));
        const contextBytes = [...context, ...attachmentContext].reduce((total, file) =>
          total + new TextEncoder().encode(file.content).byteLength, 0);
        if (contextBytes > inputLimit) {
          yield { content: [{ type: "text", text: "所选工作区资料和附件合计超过 48 KB，请减少文件后重试。" }],
            metadata: { custom: { inputReferences, activity: await finish("failed") } } };
          return;
        }
        context = usableContext([...context, ...attachmentContext]);
        const request = {
          method: "POST", headers: { "Content-Type": "application/json", Accept: "application/x-ndjson" }, signal: abortSignal,
          body: { mode, profileId, reasoningEffort: reasoningEffort || undefined, messages: messages.map((message, index) => ({
            role: message.role,
            content: (() => {
              const text = message.content.filter(part => part.type === "text").map(part => part.text).join("\n");
              if (message.role !== "user") return text;
              const refs = message.id === userMessageId ? inputReferences : messages[index + 1]?.metadata?.custom?.inputReferences;
              return messageWithReferences(text, refs, message.id === userMessageId ? attachments : []);
            })(),
            cadId: message.metadata?.custom?.cadId,
            ...(message.role === "user" && { requestId: message.id }),
          })), ...((folder || context.length) && { workspace: { enabled: true, files: context } }),
          visualPaths: references.filter(file => !file.attachmentId && file.path && !file.path.startsWith("上传/") && isVisualFile(file.path))
            .map(file => file.path).slice(0, 8),
          attachmentIds,
          visualAttachmentIds: attachments.filter(file => !/\.xlsx$/i.test(file.path)).map(file => file.attachmentId).filter(Boolean),
          activeDwg: activeDwg?.kind === "workspace" ? activeDwg.path : activeDwg?.id,
          threadId, requestId: userMessageId, cadTemplate: cadTemplate || null, workspaceId: bindingId, projectWorkspaceId: projectBindingId,
          projectDescription,
          webSearch },
        };
        if (abortSignal.aborted) return;
        clearAll();
        let data, response;
        // 网关（Cloudflare）源站读超时为 120 秒，短间隔重试只会连续撞同一堵墙，
        // 所以退避拉长到分钟级，让上游有时间恢复。
        for (const delay of [0, 3000, 15000, 45000, 120000]) {
          if (delay) {
            events = [];
            const modelRetry = data?.retryReason === "model";
            updateRun({ phase: modelRetry ? "正在重试模型" : "正在重新连接", events, poll: false });
            await waitForRetry(delay, abortSignal);
          }
          if (abortSignal.aborted) return;
          const activityId = delay ? crypto.randomUUID() : id;
          updateRun({ phase: "等待模型返回", activityId });
          data = undefined;
          response = undefined;
          try {
            response = await fetch("/api/chat", { ...request, body: JSON.stringify({ ...request.body, activityId }) });
            if (response.headers.get("content-type")?.includes("application/x-ndjson")) {
              let partial = "";
              for await (const line of streamLines(response.body)) {
                if (abortSignal.aborted) return;
                const frame = JSON.parse(line);
                if (frame.delta && !profileId) {
                  partial += frame.delta;
                  yield { content: [{ type: "text", text: partial }] };
                }
                if (Array.isArray(frame.activity)) {
                  events = frame.activity;
                  updateRun({ events, poll: false });
                }
                if (typeof frame.phase === "string") updateRun({
                  phase: frame.phase, ...(frame.pollActivity === true && { poll: true }),
                });
                if (frame.final) {
                  data = frame.final;
                  break;
                }
              }
              data ??= { error: "模型输出流提前结束。", retryable: true };
            } else {
              data = await response.json();
            }
          } catch (error) {
            if (abortSignal.aborted) return;
            data ??= { error: "连接中断，无法读取对话结果。", retryable: error.name !== "SyntaxError" };
          }
          if (abortSignal.aborted) return;
          if (data.contextUsage) setContextUsage?.(data.contextUsage);
          if (!data.retryable) break;
        }
        if (data.retryReason === "model" && data.error) {
          updateRun({ status: "failed", quietModelFailure: true });
          return;
        }
        const ok = response?.ok && !data.error;
        if (ok && data.cadId) {
          setActive("cad");
          setLocal(null);
          setGeneratedCad(data.cadId);
          setGeneratedName(data.savedPath ? fileReference(data.savedPath).label : null);
          rememberDwg({ kind: "artifact", id: data.cadId });
        }
        const planned = ok ? data.engineeringTasks ?? (data.engineeringTask ? [data.engineeringTask] : []) : [];
        if (planned.length) window.dispatchEvent(new CustomEvent("engineering-task-updated", {
          detail: { threadId, tasks: planned, task: planned[0] },
        }));
        const text = ok ? data.text : data.error;
        if (ok && folder && (data.savedPath || data.workspaceChanged)) {
          await loadFolder();
        }
        if (abortSignal.aborted) return;
        yield { content: [{ type: "text", text }],
          metadata: { custom: { inputReferences, activity: await finish(ok ? "done" : "failed"), fileId: ok ? data.fileId ?? null : null,
            engineeringTaskIds: planned.map(task => task.id),
            engineeringTaskId: planned[0]?.id ?? null,
            cadId: ok ? data.cadId : undefined,
            cadVerification: ok ? data.cadVerification : undefined,
            workflowClarification: ok ? data.workflowClarification : undefined,
            cadClarification: ok ? data.cadClarification : undefined,
            savedPath: ok ? data.savedPath : undefined, saveError: ok ? data.saveError : undefined,
            outputReceipt: ok ? data.outputReceipt : undefined,
            workspaceReferences: ok ? data.workspaceReferences : undefined,
            sources: ok ? data.sources : undefined, drawingUnit: ok ? data.drawingUnit : undefined,
            webSources: ok ? data.webSources : undefined,
            webWarning: ok ? data.webWarning : undefined, threadId } } };
      } catch {
        if (abortSignal.aborted) return;
        yield { content: [{ type: "text", text: "请求失败，请检查本地服务后再试。" }],
          metadata: { custom: { inputReferences, activity: await finish("failed") } } };
      } finally {
        if (abortSignal.aborted) updateRun({ status: "stopped" });
      }
    },
  };
}
