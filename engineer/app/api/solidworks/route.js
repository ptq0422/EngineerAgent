import { localRequest, localUser, callLocalAgent, LOCAL_MODEL_RESPONSE_TIMEOUT_MS } from "../../lib/local-agent";
import { cookieName, getConnections, presetModel, resolveConnection } from "../../lib/connections";

export const runtime = "nodejs";

// 验收读取：直连本地智能体的 COM 通路，不经过对话模型。
export async function POST(request) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工作台访问。" }, { status: 403 });
  const user = localUser(request);
  const body = await request.json().catch(() => null);
  if (!body || typeof body.path !== "string" || !/^[a-z]:[\\/].*\.(sldprt|sldasm)$/i.test(body.path)) {
    return user.reply({ error: "请选择工作区中的 SolidWorks 零件或装配体。" }, 422);
  }
  if (body.op === "acceptance") return acceptance(request, user, body);
  const result = await callLocalAgent("/solidworks-op", { ...body, user_id: user.id }, request.signal);
  return user.reply(result.data, result.status);
}

// AI 参数验收：期望值由对话中选定的大模型整理，实测值仍由 COM 读取。
async function acceptance(request, user, body) {
  const preset = presetModel(body.profileId);
  const connection = preset ? null : resolveConnection(getConnections(request.cookies.get(cookieName)?.value), "model", body.profileId);
  if (!preset && (!connection?.url || !connection.key || !connection.name)) {
    return user.reply({ error: "请在对话中选择可用的大模型后重试。" }, 503);
  }
  const result = await callLocalAgent("/solidworks-acceptance", {
    user_id: user.id, thread_id: body.threadId || "initial", path: body.path,
    messages: Array.isArray(body.messages) ? body.messages.slice(-24) : [],
    references: Array.isArray(body.references) ? body.references.slice(0, 40) : [],
    reference_documents: Array.isArray(body.referenceDocuments) ? body.referenceDocuments.slice(0, 12) : [],
    project_description: typeof body.projectDescription === "string" ? body.projectDescription.slice(0, 4000) : "",
    ...(preset ? { model_profile: preset } : { model_config_override: connection }),
  }, request.signal, LOCAL_MODEL_RESPONSE_TIMEOUT_MS);
  return user.reply(result.data, result.status);
}
