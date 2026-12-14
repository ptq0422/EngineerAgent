import { randomUUID } from "node:crypto";
import { isId } from "./wps-library";

const userCookie = "engineering-local-user";

// Allow the agent's 10-minute deadline to return its result through the proxy.
export const LOCAL_MODEL_RESPONSE_TIMEOUT_MS = 630_000;

export function localRequest(request) {
  const host = request.headers.get("host") ?? "";
  if (!/^(localhost|127\.0\.0\.1)(?::\d+)?$/.test(host) ||
      request.headers.get("sec-fetch-site") === "cross-site") return false;
  return request.method === "GET" || request.headers.get("origin") === `http://${host}`;
}

export function localUser(request) {
  const existing = request.cookies.get(userCookie)?.value;
  const hasId = isId(existing);
  const id = hasId ? existing : randomUUID();
  return {
    id,
    reply(body, status = 200) {
      const headers = { "Cache-Control": "no-store" };
      if (!hasId) headers["Set-Cookie"] = `${userCookie}=${id}; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000`;
      return Response.json(body, { status, headers });
    },
  };
}

export async function callLocalAgent(route, data, signal, timeout = 200_000) {
  const agent = process.env.ENGINEER_AGENT_URL;
  const key = process.env.AGENT_API_KEY;
  if (!agent || !key) return { status: 503, data: { error: "请先启动本地工程智能体。" } };
  try {
    const response = await fetch(new URL(route, agent), {
      method: "POST", redirect: "error",
      signal: AbortSignal.any([signal, AbortSignal.timeout(timeout)]),
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${key}` },
      body: JSON.stringify(data),
    });
    return { status: response.status, data: await response.json() };
  } catch {
    return { status: 502, data: { error: "本地智能体未响应，请检查服务状态。" } };
  }
}

export async function scopedAgentError(signal, { chat = false } = {}) {
  const agent = process.env.ENGINEER_AGENT_URL;
  if (!agent || !process.env.AGENT_API_KEY) return "请先启动本地工程智能体。";
  try {
    const response = await fetch(new URL("/health", agent), { cache: "no-store", redirect: "error",
      signal: AbortSignal.any([signal, AbortSignal.timeout(5000)]) });
    const health = response.ok ? await response.json() : null;
    if (chat && !health?.cadWpsOnly) {
      return "当前工作台连接的是旧版智能体，请启动新版后再使用对话功能。";
    }
    if (health?.workspaceOutput) return null;
    return "当前工作台连接的是旧版智能体，无法把成果保存到选定的工作区。请使用新版工作台。";
  } catch {
    return "本地工程智能体未响应，请检查服务状态。";
  }
}

export async function requestFilePreview(source, kind, index, signal) {
  const agent = process.env.ENGINEER_AGENT_URL;
  if (!agent || !process.env.AGENT_API_KEY) return Response.json({ error: "请先启动本地工程智能体。" }, { status: 503 });
  try {
    const query = new URLSearchParams({ kind, ...(index && { index }) });
    const workspacePath = /^(sldprt|sldasm|slddrw)$/.test(kind);
    const response = await fetch(new URL("/file-preview?" + query, agent), {
      method: "POST", redirect: "error", signal: AbortSignal.any([signal, AbortSignal.timeout(200_000)]),
      headers: { "Content-Type": workspacePath ? "application/json" : "application/octet-stream", Authorization: "Bearer " + process.env.AGENT_API_KEY },
      body: workspacePath ? JSON.stringify({ path: source }) : new Uint8Array(source),
    });
    const headers = {
      "Content-Type": response.headers.get("Content-Type") || "application/octet-stream",
      "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
    };
    // The mesh format and the source document let the viewer map a picked
    // mesh back to a SolidWorks component and read its parameters.
    for (const name of ["X-SW-Mesh", "X-SW-Source"]) {
      const value = response.headers.get(name);
      if (value) headers[name] = value;
    }
    return new Response(response.body, { status: response.status, headers });
  } catch {
    return Response.json({ error: "本地预览服务未响应，请稍后重试。" }, { status: 502 });
  }
}
