import { timingSafeEqual } from "node:crypto";
import { NextRequest } from "next/server";
import { completeTask, createTask, docxType, downloadTask, getTask, isId, listTemplates, maxDocxBytes, previewTask, uploadTemplate } from "../../lib/wps-library";
import { LOCAL_MODEL_RESPONSE_TIMEOUT_MS, localRequest, localUser, scopedAgentError } from "../../lib/local-agent";
import { streamLines } from "../../lib/stream-lines";
import { cookieName, getConnections, presetModel, resolveConnection } from "../../lib/connections";
import { resolveWorkspace } from "../../lib/workspace-binding";

export const runtime = "nodejs";
const respond = (body: unknown, status = 200) => Response.json(body, { status, headers: { "Cache-Control": "no-store" } });
function allowed(request: Request) {
  const auth = request.headers.get("authorization");
  const token = process.env.WPS_LIBRARY_TOKEN;
  if (auth) {
    const expected = Buffer.from(`Bearer ${token ?? ""}`);
    const actual = Buffer.from(auth);
    return !!token && expected.length === actual.length && timingSafeEqual(expected, actual);
  }
  const host = request.headers.get("host") ?? "";
  const origin = request.headers.get("origin");
  const site = request.headers.get("sec-fetch-site");
  return /^(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?$/.test(host) &&
    site !== "cross-site" && (request.method === "GET" || origin === `http://${host}` || origin === `https://${host}`);
}
const denied = () => respond({ error: "请从本机页面访问，或使用配置的 Bearer 令牌。" }, 401);
function failed(error: unknown) {
  if ((error as NodeJS.ErrnoException).code === "ENOENT") return respond({ error: "模板或任务不存在。" }, 404);
  if ((error as NodeJS.ErrnoException).code) return respond({ error: "共享目录访问失败，请检查挂载和读写权限。" }, 500);
  return respond({ error: error instanceof Error ? error.message : "操作失败。" }, 400);
}

export async function GET(request: NextRequest) {
  if (!allowed(request)) return denied();
  try {
    const file = request.nextUrl.searchParams.get("file");
    const task = request.nextUrl.searchParams.get("task");
    const preview = request.nextUrl.searchParams.get("preview");
    if (preview !== null) {
      const bytes = await previewTask(preview);
      if (!bytes) return respond({ error: "尚无文档预览。" }, 404);
      return new Response(new Uint8Array(bytes), { headers: { "Content-Type": "application/pdf",
        "Content-Disposition": "inline", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff" } });
    }
    if (task !== null) return respond(await getTask(task));
    if (file !== null) {
      const bytes = await downloadTask(file);
      if (!bytes) return respond({ error: "请先保存并完成生成任务。" }, 409);
      return new Response(new Uint8Array(bytes), { headers: { "Content-Type": docxType, "Cache-Control": "no-store",
        "Content-Disposition": `attachment; filename="document-${file}.docx"`, "X-Content-Type-Options": "nosniff" } });
    }
    return respond({ templates: await listTemplates(), generationAvailable: Boolean(process.env.ENGINEER_AGENT_URL) });
  } catch (error) { return failed(error); }
}

export async function POST(request: NextRequest) {
  if (!allowed(request)) return denied();
  try {
    if (Number(request.headers.get("content-length")) > maxDocxBytes + 160_000) return respond({ error: "上传超过 12 MB。" }, 413);
    if (request.headers.get("content-type")?.includes("multipart/form-data")) {
      const form = await request.formData();
      const file = form.get("file");
      const title = form.get("title");
      if (!(file instanceof File) || !/\.docx$/i.test(file.name) || file.size > maxDocxBytes) return respond({ error: "请上传不超过 12 MB 的 DOCX。" }, 400);
      return respond(await uploadTemplate(Buffer.from(await file.arrayBuffer()),
        ((typeof title === "string" && title.trim()) || file.name.replace(/\.docx$/i, "")).slice(0, 100)), 201);
    }
    const body = await request.json();
    if ((body.action === "create" || body.action === "generate") && typeof body.templateId === "string" && isId(body.templateId) &&
        typeof body.instruction === "string" && body.instruction.trim() && body.instruction.length <= 6000) {
      const instruction = body.instruction.trim();
      const profile = typeof body.modelProfile === "string" ? body.modelProfile.split(":") : [];
      const preset = profile[0] === "model" ? presetModel(profile[1]) : undefined;
      const model = profile[0] === "model" && !preset ? resolveConnection(getConnections(request.cookies.get(cookieName)?.value), "model", profile[1]) : null;
      if (profile[0] === "model" && !preset && (!model?.url || !model?.name || !model?.key))
        return respond({ error: "模型 API 配置不完整。" }, 400);
      if (body.action === "create") return respond(await createTask(body.templateId, instruction), 201);
      const agent = process.env.ENGINEER_AGENT_URL;
      const token = process.env.AGENT_API_KEY;
      if (!agent || !token) return respond({ error: "请先启动本地工程智能体。" }, 503);
      const user = localRequest(request) ? localUser(request) : null;
      const workspacePath = body.workspaceId && user ? await resolveWorkspace(user.id, body.workspaceId) : null;
      const projectPath = body.projectId && user ? await resolveWorkspace(user.id, body.projectId) : null;
      if (body.workspaceId && !workspacePath) return respond({ error: "工作区绑定不可用，请返回工作台重新选择文件夹。" }, 404);
      if (body.projectId && !projectPath) return respond({ error: "项目目录绑定不可用，请返回工作台检查项目设置。" }, 404);
      if (workspacePath || projectPath) {
        const error = await scopedAgentError(request.signal);
        if (error) return respond({ error }, 503);
      }
      const projectDescription = typeof body.projectDescription === "string" ? body.projectDescription.slice(0, 4000) : "";
      const task = await createTask(body.templateId, instruction, body.threadId);
      let savedPath: string | undefined;
      let saveError: string | undefined;
      let outputReceipt: string | undefined;
      let preview = false;
      try {
        const result = await fetch(new URL("/wps", agent), {
          method: "POST", redirect: "error", signal: AbortSignal.timeout(LOCAL_MODEL_RESPONSE_TIMEOUT_MS),
          headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", Accept: "application/x-ndjson" },
          body: JSON.stringify({ activity_id: user && typeof body.activityId === "string" && isId(body.activityId) ? body.activityId : undefined,
            template_title: task.title, template_id: body.templateId, thread_id: body.threadId || "initial", model_profile: preset, model_config_override: model, task_id: task.id, instruction, user_id: user?.id,
            workspace_path: workspacePath, project_path: projectPath, project_description: projectDescription }),
        });
        let status = result.status;
        let data;
        if (result.body && result.headers.get("content-type")?.includes("application/x-ndjson")) {
          for await (const line of streamLines(result.body)) {
            const frame = JSON.parse(line);
            if (frame.final) {
              data = frame.final;
              status = frame.status ?? status;
              break;
            }
          }
        } else {
          data = await result.json().catch(() => null);
        }
        if (status < 400 && data?.engineeringTask) return (user?.reply ?? respond)({ ...task, engineeringTask: data.engineeringTask, status: data.engineeringTask.status }, 201);
        if (status >= 400 || data?.verified !== true || !Number.isInteger(data.replacedCount) || data.replacedCount < 1) {
          return respond({ error: typeof data?.error === "string" ? data.error : "WPS 生成失败。" },
            status === 422 ? 422 : 502);
        }
        savedPath = data.savedPath;
        saveError = data.saveError;
        outputReceipt = data.outputReceipt;
        preview = data.preview === true;
      } catch {
        return respond({ error: "本地智能体连接中断或超时，请检查 WPS 状态。" }, 502);
      }
      return (user?.reply ?? respond)(await completeTask(task.id, {
        verified: true, savedPath, saveError, outputReceipt, preview,
      }), 201);
    }
    if (body.action === "complete" && typeof body.taskId === "string" && isId(body.taskId)) {
      return respond(await completeTask(body.taskId));
    }
    return respond({ error: "请提供有效模板 ID 和任务说明，或有效任务 ID。" }, 400);
  } catch (error) { return failed(error); }
}
