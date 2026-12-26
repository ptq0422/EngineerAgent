import { localRequest, localUser, callLocalAgent } from "../../lib/local-agent";

export const runtime = "nodejs";

// 验收读取：直连本地智能体的 COM 通路，不经过对话模型。
export async function POST(request) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工作台访问。" }, { status: 403 });
  const user = localUser(request);
  const body = await request.json().catch(() => null);
  if (!body || typeof body.path !== "string" || !/^[a-z]:[\\/].*\.(sldprt|sldasm)$/i.test(body.path)) {
    return user.reply({ error: "请选择工作区中的 SolidWorks 零件或装配体。" }, 422);
  }
  const result = await callLocalAgent("/solidworks-op", { ...body, user_id: user.id }, request.signal);
  return user.reply(result.data, result.status);
}
