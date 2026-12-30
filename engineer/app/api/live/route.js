import { callLocalAgent, localRequest, localUser } from "../../lib/local-agent";
import { cookieName, getConnections, presetModel, resolveConnection } from "../../lib/connections";
import { liveLocation, locationSettings } from "./location";

export const runtime = "nodejs";

export async function POST(request) {
  if (!localRequest(request)) return new Response(null, { status: 403 });
  const user = localUser(request);
  const body = await request.json().catch(() => null);
  if (!body) return user.reply({ error: "请求格式错误" }, 422);
  let location;
  try {
    if (["settings", "choose", "reset"].includes(body.action)) {
      const preference = await locationSettings(user, body.action, request.signal);
      return preference instanceof Response ? preference : user.reply(preference);
    }
    if (["start", "files", "reference"].includes(body.action)) {
      location = await liveLocation(user, body, request.signal);
      if (body.action === "start" && location.thread) location.messages = body.messages;
      if (body.action === "reference") return new Response(location, { headers: {
        "Content-Type": "application/octet-stream", "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
      } });
      if (body.action === "files") return user.reply(location);
    }
  } catch (error) {
    return user.reply({ error: error.code ? "无法访问工程文件夹或零件" : error.message }, 422);
  }
  const { action, session, text, pick, picks, images, documents } = body;
  const model = {};
  if (action === "send" && typeof body.modelProfile === "string" && body.modelProfile.startsWith("model:")) {
    const id = body.modelProfile.slice(6);
    const preset = presetModel(id);
    if (preset) model.model_profile = preset;
    else {
      const connection = resolveConnection(getConnections(request.cookies.get(cookieName)?.value), "model", id);
      if (!connection?.url || !connection.name || !connection.key) return user.reply({ error: "模型 API 配置不完整。" }, 400);
      model.model_config_override = connection;
    }
  }
  const result = await callLocalAgent("/live", {
    action, session, text, pick, picks, images, documents, ...location, user_id: user.id,
    web_search: body.webSearch !== false, ...model,
  }, request.signal);
  return user.reply(result.data, result.status);
}

export async function GET(request) {
  if (!localRequest(request)) return new Response(null, { status: 403 });
  const user = localUser(request);
  const params = request.nextUrl.searchParams;
  const session = params.get("session");
  const mesh = params.get("mesh");
  if (!/^[a-f0-9-]{36}$/.test(session) || (mesh && !/^[a-f0-9]{32}$/.test(mesh))) {
    return user.reply({ error: "会话无效" }, 422);
  }
  try {
    const path = `/live/${session}/${mesh || "events"}?user=${user.id}`;
    const upstream = await fetch(new URL(path, process.env.ENGINEER_AGENT_URL), {
      headers: { Authorization: "Bearer " + process.env.AGENT_API_KEY },
      signal: request.signal, cache: "no-store", redirect: "error",
    });
    if (!upstream.ok) return new Response(null, { status: upstream.status });
    return new Response(upstream.body, { headers: {
      "Content-Type": mesh ? upstream.headers.get("Content-Type") || "model/stl" : "text/event-stream; charset=utf-8",
      "Cache-Control": "no-store, no-transform", "X-Accel-Buffering": "no",
    } });
  } catch {
    return new Response(null, { status: 502 });
  }
}
