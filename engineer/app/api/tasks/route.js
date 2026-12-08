import { localRequest, localUser, callLocalAgent } from "../../lib/local-agent";

export const runtime = "nodejs";

export async function GET(request) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工作台访问。" }, { status: 403 });
  const user = localUser(request);
  const query = new URL(request.url).searchParams;
  const thread_id = query.get("thread") || "initial";
  if (query.has("file")) {
    const agent = process.env.ENGINEER_AGENT_URL;
    if (!agent) return user.reply({ error: "请先启动工程智能体。" }, 503);
    const result = await fetch(new URL("/task-file", agent), {
      method: "POST", headers: { "Content-Type": "application/json", Authorization: `Bearer ${process.env.AGENT_API_KEY}` },
      body: JSON.stringify({ user_id: user.id, thread_id, task_id: query.get("file"), action: query.get("preview") === "1" ? "preview" : "download", preview_page: query.has("page") ? Number(query.get("page")) : undefined }),
      signal: request.signal,
    });
    return new Response(result.body, { status: result.status, headers: {
      "Content-Type": result.headers.get("Content-Type") || "application/octet-stream",
      "Content-Disposition": result.headers.get("Content-Disposition") || "attachment",
      "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    } });
  }
  const result = await callLocalAgent("/tasks", { user_id: user.id, thread_id, action: "list" }, request.signal);
  return user.reply(result.data, result.status);
}

export async function POST(request) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工作台访问。" }, { status: 403 });
  const user = localUser(request);
  const body = await request.json();
  const result = await callLocalAgent("/tasks", { ...body, user_id: user.id }, request.signal);
  return user.reply(result.data, result.status);
}
