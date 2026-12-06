import { localRequest, localUser, callLocalAgent } from "../../lib/local-agent";
import { resolveWorkspace } from "../../lib/workspace-binding";
import { isId } from "../../lib/wps-library";

const respond = (body, status = 200) => Response.json(body, {
  status, headers: { "Cache-Control": "no-store" },
});

export async function POST(request) {
  if (!localRequest(request)) return respond({ error: "请从本机工程工作台访问。" }, 403);
  const user = localUser(request);
  try {
    const body = await request.json();
    if (typeof body.threadId !== "string" || !body.threadId || body.threadId.length > 100 ||
        typeof body.source !== "string" || !body.source || body.source.length > 1500 ||
        (body.binding && !isId(body.binding))) {
      return user.reply({ error: "当前图纸分析请求无效。" }, 400);
    }
    let workspacePath;
    if (body.binding) {
      workspacePath = await resolveWorkspace(user.id, body.binding);
      if (!workspacePath) return user.reply({ error: "工作区绑定不可用，请重新选择文件夹。" }, 404);
    } else {
      const preferences = await callLocalAgent("/preferences", { user_id: user.id, thread_id: body.threadId }, request.signal);
      workspacePath = preferences.data.conversationFolder;
    }
    const result = await callLocalAgent("/cad-analysis", {
      user_id: user.id,
      thread_id: body.threadId,
      source: body.source,
      workspace_path: workspacePath,
      max_entities: 5000,
    }, request.signal);
    return user.reply(result.data, result.status);
  } catch {
    return user.reply({ error: "无法启动图纸分析。" }, 500);
  }
}

export async function GET(request) {
  if (!localRequest(request)) return new Response(null, { status: 403 });
  const user = localUser(request);
  const query = request.nextUrl.searchParams;
  const report = query.get("report");
  const threadId = query.get("thread") || "initial";
  const format = query.get("format") || "xlsx";
  if (!isId(report) || threadId.length > 100 || !["json", "xlsx"].includes(format)) {
    return user.reply({ error: "分析报告下载请求无效。" }, 400);
  }
  if (!process.env.ENGINEER_AGENT_URL || !process.env.AGENT_API_KEY) {
    return user.reply({ error: "请先启动本地工程智能体。" }, 503);
  }
  const result = await fetch(new URL("/cad-analysis-file", process.env.ENGINEER_AGENT_URL), {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${process.env.AGENT_API_KEY}` },
    body: JSON.stringify({ user_id: user.id, thread_id: threadId, report_id: report, format }),
    signal: request.signal,
  });
  return new Response(result.body, { status: result.status,
    headers: { "Content-Type": result.headers.get("Content-Type") || "application/octet-stream",
      "Content-Disposition": result.headers.get("Content-Disposition") || "attachment", "Cache-Control": "no-store" } });
}
