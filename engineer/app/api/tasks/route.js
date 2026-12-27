import { localRequest, localUser, callLocalAgent, LOCAL_MODEL_RESPONSE_TIMEOUT_MS } from "../../lib/local-agent";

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
      body: JSON.stringify({ user_id: user.id, thread_id, task_id: query.get("file"),
        action: query.has("motionPart") ? "motion_model" : query.has("livePart") ? "live_model" : query.get("verification") === "1" ? (query.get("preview") === "1" ? "verification_preview" : "verification")
          : query.get("partial") === "1" ? "partial" : query.get("report") === "1" ? "report"
            : query.get("snapshot") === "1" ? "model_snapshot"
            : query.get("preview") === "1" ? "preview" : "download",
        preview_model: query.has("model") ? Number(query.get("model")) : undefined,
        preview_part: query.get("motionPart") || query.get("livePart") || undefined,
        mesh_version: query.has("motionPart") ? query.get("v") : query.get("staticVersion") || undefined,
        preview_page: query.has("page") ? Number(query.get("page")) : undefined }),
      signal: request.signal,
    });
    const headers = {
      "Content-Type": result.headers.get("Content-Type") || "application/octet-stream",
      "Content-Disposition": result.headers.get("Content-Disposition") || "attachment",
      "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    };
    for (const name of ["X-SW-Mesh", "X-SW-Source", "X-SW-Box"]) {
      const value = result.headers.get(name);
      if (value) headers[name] = value;
    }
    return new Response(result.body, { status: result.status, headers });
  }
  const result = await callLocalAgent("/tasks", { user_id: user.id, thread_id, action: "list" }, request.signal);
  return user.reply(result.data, result.status);
}

export async function POST(request) {
  if (!localRequest(request)) return Response.json({ error: "请从本机工作台访问。" }, { status: 403 });
  const user = localUser(request);
  const body = await request.json();
  const prepareMotion = body.action === "prepare_motion";
  const result = await callLocalAgent("/tasks", { ...body, user_id: user.id },
    request.signal, prepareMotion ? LOCAL_MODEL_RESPONSE_TIMEOUT_MS : undefined);
  return user.reply(result.data, result.status);
}
