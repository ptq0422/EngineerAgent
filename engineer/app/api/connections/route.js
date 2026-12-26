import { NextResponse } from "next/server";
import { cookieName, getConnections, modelProfiles, publicSettings, saveConnection } from "../../lib/connections";
import { modelChoices } from "../../lib/model-choices";
import { requestUpstream } from "../../lib/upstream";

const blueSample = "iVBORw0KGgoAAAANSUhEUgAAADAAAAAwCAIAAADYYG7QAAAAY0lEQVR4nM3OMQEAMAyAMIZ/z91fAyUK8mAokRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJkRiJ8TqwfUfjAV+0enjUAAAAAElFTkSuQmCC";

async function availablePresets(request) {
  const agent = process.env.ENGINEER_AGENT_URL;
  let health;
  try {
    if (agent) {
      const signal = AbortSignal.any([request.signal, AbortSignal.timeout(3000)]);
      const response = await fetch(new URL("/health", agent), { cache: "no-store", redirect: "error", signal });
      if (response.ok) health = await response.json();
    }
  } catch {}
  const presets = Array.isArray(health?.models) ? health.models.filter(name => typeof name === "string") : [];
  return { presets, preferredPreset: typeof health?.model === "string" ? health.model : undefined,
    reasoningEfforts: health?.reasoningEfforts };
}

export async function GET(request) {
  return Response.json(await availablePresets(request), { headers: { "Cache-Control": "no-store" } });
}

export async function POST(request) {
  const origin = request.headers.get("origin");
  const host = request.headers.get("host");
  if (!/^(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$/.test(host ?? "") ||
      ![`http://${host}`, `https://${host}`].includes(origin)) {
    return Response.json({ error: "请在本机工作台中保存设置。" }, { status: 403 });
  }
  const body = await request.json().catch(() => null);
  if (!["model", "agent", "analysis"].includes(body?.mode)) {
    return Response.json({ error: "无效的接入类型。" }, { status: 400 });
  }
  const id = request.cookies.get(cookieName)?.value;
  const { mode } = body;
  const connections = getConnections(id);
  const profileId = mode === "model" ? body.profileId : undefined;
  const current = mode === "model" ? modelProfiles(connections).find(entry => entry.id === profileId) : connections.agent;
  if (profileId && !current) return Response.json({ error: "这条模型配置已失效，请刷新页面。" }, { status: 409 });
  let value;
  if (mode === "analysis") {
    value = body.profileId;
    const presets = typeof value === "string" && value.startsWith("preset/") ? await availablePresets(request) : {};
    const choices = modelChoices({ ...publicSettings(connections), ...presets });
    if (typeof value !== "string" || (value && !choices.some(choice => choice.value === `model:${value}`))) {
      return Response.json({ error: "请选择已接入且可用的模型。" }, { status: 400 });
    }
  } else if (body.reset !== true) {
    const text = field => typeof body[field] === "string" ? body[field].trim() : "";
    const raw = text("url");
    const url = raw.length <= 2048 ? URL.parse(raw) : null;
    if (!url || !["https:", "http:"].includes(url.protocol) || url.username || url.password || url.hash ||
        (mode === "model" && url.search)) {
      return Response.json({ error: "请输入有效的 HTTP 或 HTTPS 接口地址。" }, { status: 400 });
    }
    const key = text("key") || (current?.url === url.href && !body.clearKey ? current.key : "");
    const name = text("name");
    if (key.length > 4096 || /[\r\n]/.test(key) || name.length > 250 || (mode === "model" && (!name || !key))) {
      return Response.json({ error: "请检查模型名称和密钥。更换模型地址时需要重新输入密钥。" }, { status: 400 });
    }
    value = { url: url.href, key, ...(mode === "model" ? { name } : {}) };
  }
  if (mode !== "analysis" && (body.test === true || (mode === "model" && body.test === "vision"))) {
    if (!value) return Response.json({ error: "请先填写连接配置。" }, { status: 400 });
    const vision = body.test === "vision";
    const content = vision ? [
      { type: "text", text: "What is the dominant color of the image? Reply with only one English color word." },
      { type: "image_url", image_url: { url: "data:image/png;base64," + blueSample } },
    ] : "这是一条连接测试。请只回复 OK。";
    const result = await requestUpstream(value, mode, [{ role: "user", content }], request.signal, vision ? 60_000 : 15_000,
      undefined, undefined, { probe: true });
    if (result.error) return Response.json({ error: result.error }, { status: 502 });
    if (vision && !/^(?:["'`*\s]*blue["'`*.!\s]*|蓝色[。\s]*)$/i.test(result.text.trim())) {
      return Response.json({ error: "接口返回了文字，但未正确识别测试图片。请核对模型 ID 及该接口是否接受 image_url 图片输入。" }, { status: 422 });
    }
    return Response.json({ ok: true });
  }
  let saved;
  try { saved = saveConnection(id, mode, value, profileId); }
  catch { return Response.json({ error: "无法保存本地配置，请检查服务端数据目录的写入权限。" }, { status: 500 }); }
  if (!saved) return Response.json({ error: "最多可以保存 20 条模型配置。" }, { status: 409 });
  const { token, maxAge, settings, profileId: savedId } = saved;
  const response = NextResponse.json({ settings, profileId: savedId }, { headers: { "Cache-Control": "no-store" } });
  response.cookies.set(cookieName, token, { httpOnly: true, sameSite: "strict", path: "/", maxAge,
    secure: origin.startsWith("https:") });
  return response;
}
