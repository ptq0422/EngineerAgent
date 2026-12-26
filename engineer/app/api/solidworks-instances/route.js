import { callLocalAgent, localRequest, localUser } from "../../lib/local-agent";

export const runtime = "nodejs";

async function forward(request, body) {
  const user = localUser(request);
  const result = await callLocalAgent("/solidworks-instances", body, request.signal, 70_000);
  return user.reply(result.data, result.status);
}

export function GET(request) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工作台访问。" }, { status: 403 });
  return forward(request, { action: "list" });
}

export async function POST(request) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工作台访问。" }, { status: 403 });
  const body = await request.json().catch(() => null);
  if (!["limit", "analysis-limit"].includes(body?.action) || !Number.isInteger(body.limit) || body.limit < 1 || body.limit > 4) {
    return Response.json({ error: "实例请求格式无效。" }, { status: 422 });
  }
  return forward(request, { action: body.action, limit: body.limit });
}
