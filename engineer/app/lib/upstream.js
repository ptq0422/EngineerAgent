import { setTimeout as sleep } from "node:timers/promises";
import retryPolicy from "../../model-retry.json";
import { streamLines } from "./stream-lines";

const statusDetails = {
  400: "接口拒绝了请求参数，请检查模型 ID 或智能体请求格式。",
  401: "身份验证失败，请检查 API 密钥或令牌。",
  403: "访问被拒绝，请检查凭据权限或模型访问权限。",
  404: "接口或模型未找到，请检查接口地址和模型 ID。",
  405: "该地址不接受 POST 请求。",
  422: "接口无法处理当前请求格式，请检查模型参数或智能体协议。",
  429: "请求受限，请检查调用频率或剩余配额。",
};

export async function requestUpstream(connection, mode, messages, signal, timeout, workspace, localUserId, context = {}) {
  // The local Python agent owns its retries. Only standalone model calls
  // without an agent can safely be repeated here.
  if (mode !== "model" || context.probe) {
    return requestOnce(connection, mode, messages, signal, timeout, workspace, localUserId, context);
  }
  const { delaysSeconds, jitterFraction } = retryPolicy;
  const end = performance.now() + timeout;
  let emitted = false;
  const direct = { ...context, onDelta: context.onDelta && (delta => {
    emitted = true;
    return context.onDelta(delta);
  }) };
  for (let attempt = 0; ; attempt++) {
    const remaining = Math.ceil(end - performance.now());
    if (remaining <= 0 || signal.aborted) return { error: "模型请求已停止或超时。" };
    const result = await requestOnce(connection, mode, messages, signal, remaining, workspace, localUserId, direct);
    if (!result.retryable || emitted || signal.aborted || attempt >= delaysSeconds.length) return result;
    const delay = Math.max(result.retryAfter || 0, delaysSeconds[attempt] * (1 + Math.random() * jitterFraction));
    if (performance.now() + delay * 1000 >= end) return result;
    await context.onPhase?.(`模型暂未响应，约 ${Math.round(delay)} 秒后进行第 ${attempt + 2}/${delaysSeconds.length + 1} 次尝试。`);
    await sleep(delay * 1000, undefined, { signal });
    await context.onPhase?.("等待模型响应");
  }
}

async function requestOnce(connection, mode, messages, signal, timeout, workspace, localUserId, context) {
  const model = mode === "model";
  const { url, name, key } = connection;
  let response;
  const deadline = AbortSignal.timeout(timeout);
  try {
    response = await fetch(model ? `${url.replace(/\/+$/, "")}/chat/completions` : url, {
      method: "POST", redirect: "manual", signal: AbortSignal.any([signal, deadline]),
      headers: { "Content-Type": "application/json", ...(key ? { Authorization: `Bearer ${key}` } : {}) },
      body: JSON.stringify(model ? { model: name, messages, ...(context.onDelta && { stream: true }) } : {
        messages, thread_id: context.threadId || "initial", request_id: context.requestId || "", cad_template: context.cadTemplate || null, model_config_override: context.modelConfig, ...(workspace && { workspace }), ...(context.projectDescription && { project_description: context.projectDescription }),
        ...(localUserId && { user_id: localUserId, model_profile: context.modelProfile, stream: Boolean(context.onActivity || context.onHeartbeat), activity_id: context.activityId, workspace_path: context.workspacePath, project_path: context.projectPath, active_dwg: context.activeDwg, active_model: context.activeModel,
          web_search: context.webSearch, reasoning_effort: context.reasoningEffort,
          analysis_model: context.analysisModel,
          attachment_ids: context.attachmentIds, visual_paths: context.visualPaths }),
      }),
    });
    if (!response.ok) {
      const status = response.status;
      if (localUserId) {
        const data = await response.json().catch(() => null);
        if (typeof data?.error === "string") return { error: data.error, retryReason: data.retryReason, status };
      }
      const hint = statusDetails[status] || (status >= 500 ? "上游服务发生错误。" :
        status >= 300 && status < 400 ? "接口返回重定向，请填写最终地址。" : "接口拒绝了请求。");
      const after = response.headers.get("retry-after");
      const retryAfter = Number.isFinite(Number(after)) ? Number(after) : (Date.parse(after) - Date.now()) / 1000;
      const failure = model && [400, 429].includes(status) ? (await response.json().catch(() => null))?.error : null;
      const quota = [failure?.code, failure?.type].includes("insufficient_quota");
      const wrapped = status === 400 && (/^Upstream request failed\.?$/i.test(failure?.message) ||
        ["get_channel_failed", "no_available_channel"].includes(failure?.code));
      await response.body?.cancel().catch(() => {});
      return { error: `HTTP ${status}：${hint}`, retryAfter,
        retryable: !quota && (wrapped || status === 408 || status === 429 || status >= 500) };
    }
    const type = response.headers.get("content-type") || "";
    if (type.includes("application/x-ndjson")) {
      for await (const line of streamLines(response.body)) {
        const frame = JSON.parse(line);
        if (Array.isArray(frame.activity)) await context.onActivity?.(frame.activity);
        if (localUserId && typeof frame.planning === "string") await context.onPlanning?.(frame.planning);
        if (localUserId && frame.requirementsPreview) await context.onRequirementsPreview?.(frame.requirementsPreview);
        if (frame.delta) await context.onDelta?.(frame.delta);
        if (frame.heartbeat) await context.onHeartbeat?.();
        if (frame.final) return frame.final;
      }
      return { error: "模型输出流提前结束。", retryable: true };
    }
    if (model && context.onDelta && type.includes("text/event-stream")) {
      let text = "";
      let finished = false;
      for await (const line of streamLines(response.body)) {
        if (!line.startsWith("data:")) continue;
        const raw = line.slice(5).trim();
        if (raw === "[DONE]") { finished = true; break; }
        const frame = JSON.parse(raw);
        if (frame.error) return { error: "模型接口返回错误。", retryable:
          ["server_error", "overloaded_error", "rate_limit_exceeded", "no_available_channel", "get_channel_failed"]
            .includes(frame.error.code || frame.error.type) };
        const choice = frame.choices?.[0];
        if (choice?.finish_reason === "content_filter" || choice?.delta?.refusal) return { error: "模型拒绝了此请求。" };
        if (choice?.finish_reason === "length" && !text && !choice.delta?.content) return { error: "模型已达到输出上限。" };
        if (choice?.finish_reason) finished = true;
        const delta = choice?.delta?.content;
        if (typeof delta === "string" && delta) {
          text += delta;
          await context.onDelta(delta);
        }
      }
      return finished && text.trim() ? { text } : { error: "模型输出流提前结束或未返回正文。", retryable: !text.trim() };
    }
    const raw = await response.text();
    if (model && !raw.trim()) return { error: "模型未返回正文。", retryable: true };
    let data;
    try { data = JSON.parse(raw); }
    catch { return { error: "接口已响应，但返回内容不是 JSON。" }; }
    const text = model ? data?.choices?.[0]?.message?.content : data?.text;
    if (typeof text !== "string" || !text.trim()) {
      const choice = data?.choices?.[0];
      return { error: `接口已响应，但 ${model ? "choices[0].message.content" : "text"} 缺失或为空。`,
        retryable: model && !!choice && !choice.message?.refusal && !choice.message?.tool_calls?.length &&
          !["content_filter", "length"].includes(choice.finish_reason) };
    }
    return { text, fileId: data.fileId,
      ...(localUserId && { cadId: data.cadId, cadVerification: data.cadVerification, workflowClarification: data.workflowClarification, cadClarification: data.cadClarification, engineeringTasks: data.engineeringTasks, engineeringTask: data.engineeringTask,
        sources: data.sources, drawingUnit: data.drawingUnit, savedPath: data.savedPath, saveError: data.saveError,
        outputReceipt: data.outputReceipt, webSources: data.webSources,
        workspaceChanged: data.workspaceChanged, webWarning: data.webWarning,
        contextUsage: data.contextUsage }) };
  } catch (error) {
    if (deadline.aborted) return { error: `连接超时（${timeout / 1000} 秒）。`, retryable: true };
    const code = error.cause?.code;
    if (["ENOTFOUND", "EAI_AGAIN"].includes(code)) return { error: `无法解析主机名（${code}）。`, retryable: code === "EAI_AGAIN" };
    if (code === "ECONNREFUSED") return { error: "目标拒绝连接（ECONNREFUSED），请检查端口和服务状态。", retryable: true };
    if (["CERT_HAS_EXPIRED", "DEPTH_ZERO_SELF_SIGNED_CERT", "UNABLE_TO_VERIFY_LEAF_SIGNATURE", "ERR_TLS_CERT_ALTNAME_INVALID"].includes(code)) {
      return { error: `TLS 证书验证失败（${code}）。` };
    }
    return { error: "网络连接中断，请检查接口地址及服务状态。", retryable: !signal.aborted && !(error instanceof SyntaxError) };
  }
}
