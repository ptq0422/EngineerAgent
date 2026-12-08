import { localRequest, localUser, requestFilePreview } from "../../../lib/local-agent";
import { isId } from "../../../lib/wps-library";

export async function GET(request, { params }) {
  if (!localRequest(request)) return new Response(null, { status: 403 });
  const user = localUser(request);
  const { id } = await params;
  const threadId = request.nextUrl.searchParams.get("thread") || "initial";
  if (!isId(id) || threadId.length > 100) return user.reply({ error: "分析报告下载请求无效。" }, 400);
  const result = await fetch(new URL("/cad-analysis-file", process.env.ENGINEER_AGENT_URL), {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: `Bearer ${process.env.AGENT_API_KEY}` },
    body: JSON.stringify({ user_id: user.id, thread_id: threadId, report_id: id, format: "xlsx" }),
    signal: request.signal,
  });
  if (result.ok && request.nextUrl.searchParams.get("preview") === "1") {
    return requestFilePreview(await result.arrayBuffer(), "xlsx", request.nextUrl.searchParams.get("sheet"), request.signal);
  }
  return new Response(result.body, { status: result.status,
    headers: { "Content-Type": result.headers.get("Content-Type") || "application/octet-stream",
      "Content-Disposition": result.headers.get("Content-Disposition") || "attachment", "Cache-Control": "no-store" } });
}
