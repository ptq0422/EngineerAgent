import { callLocalAgent, localRequest, localUser } from "../../lib/local-agent";

export const runtime = "nodejs";

async function forward(request, payload) {
  const result = await callLocalAgent("/desktop-apps", payload, request.signal);
  return localUser(request).reply(result.data, result.status);
}

export async function GET(request) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工作台访问。" }, { status: 403 });
  return forward(request, {});
}

export async function POST(request) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工作台访问。" }, { status: 403 });
  return forward(request, await request.json());
}
