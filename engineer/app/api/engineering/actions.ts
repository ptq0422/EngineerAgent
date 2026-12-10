// POST 的处理单元：每个 action 一个独立函数，由 ACTIONS 映射分发。
// 校验不通过时直接返回 400，与原先「条件不满足继续往下落、最终 400」等价。
import { lstat, mkdir, rename, unlink, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { randomUUID } from "node:crypto";
import { NextRequest } from "next/server";
import { validateCadTemplateProfile } from "../../lib/cad-library";
import { callLocalAgent, localUser } from "../../lib/local-agent";
import { registerWorkspace, resolveWorkspace } from "../../lib/workspace-binding";
import { FolderPickerError, pickWindowsFolder } from "../../lib/windows-folder-picker";
import { accepted, directory, maxBytes, respond, sidecarName, templateProfileName, units } from "./shared";

export type ActionContext = { body: Record<string, any>; request: NextRequest };
export type ActionHandler = (context: ActionContext) => Promise<Response>;

const invalid = () => respond({ error: "请求参数无效。" }, 400);

// 转发给本地智能体：统一「校验 → 调用 → 回包」的形态。
function forward(path: string, build: (body: Record<string, any>, userId: string) => Record<string, unknown>): ActionHandler {
  return async ({ body, request }) => {
    const user = localUser(request);
    const result = await callLocalAgent(path, build(body, user.id), request.signal);
    return user.reply(result.data, result.status);
  };
}

const webReference: ActionHandler = async (context) => {
  const { body, request } = context;
  if (typeof body.referenceId !== "string" || !/^[0-9a-f]{32}$/.test(body.referenceId) ||
      typeof body.add !== "boolean") return invalid();
  const user = localUser(request);
  const result = await callLocalAgent("/web-reference",
    { user_id: user.id, reference_id: body.referenceId, add: body.add }, request.signal);
  return user.reply(result.data, result.status);
};

const deleteStandard: ActionHandler = async ({ body }) => {
  if (typeof body.name !== "string" || !accepted("cad", body.name)) return invalid();
  const path = resolve(directory("cad")!, body.name);
  const entry = await lstat(path).catch(error => {
    if (error.code === "ENOENT") return null;
    throw error;
  });
  if (!entry?.isFile()) return respond({ error: "找不到该规范文件。" }, 404);
  await unlink(path);
  return respond({ deleted: body.name });
};

const saveTemplateProfile: ActionHandler = async ({ body }) => {
  if (typeof body.template !== "string" || !accepted("cad-templates", body.template)) return invalid();
  const errors = validateCadTemplateProfile(body.profile);
  if (errors.length) return respond({ error: "CAD 模板档案校验失败。", details: errors }, 400);
  const root = directory("cad-templates")!;
  const templatePath = resolve(root, body.template);
  const templateInfo = await lstat(templatePath);
  if (!templateInfo.isFile()) return respond({ error: "CAD 模板不存在。" }, 404);
  const profilePath = resolve(root, templateProfileName(body.template));
  const pendingPath = `${profilePath}.${randomUUID()}.pending`;
  await writeFile(pendingPath, JSON.stringify(body.profile, null, 2), { flag: "wx" });
  try { await rename(pendingPath, profilePath); }
  catch (error) { await unlink(pendingPath).catch(() => undefined); throw error; }
  return respond({ template: body.template, profileName: templateProfileName(body.template) });
};

const setPreferences: ActionHandler = async (context) => {
  const { body, request } = context;
  if (!units.has(body.unit)) return invalid();
  const user = localUser(request);
  const result = await callLocalAgent("/preferences", { user_id: user.id, unit: body.unit }, request.signal);
  return user.reply(result.data, result.status);
};

const setTemplate: ActionHandler = async (context) => {
  const { body, request } = context;
  if (typeof body.template !== "string" || !(body.template === "" || accepted("cad-templates", body.template))) {
    return invalid();
  }
  const user = localUser(request);
  const result = await callLocalAgent("/preferences", { user_id: user.id, template: body.template }, request.signal);
  return user.reply(result.data, result.status);
};

const clearOutputFolder: ActionHandler = async (context) => {
  const { body, request } = context;
  if (body.folder !== "") return invalid();
  const user = localUser(request);
  const result = await callLocalAgent("/preferences", { user_id: user.id, output_folder: body.folder }, request.signal);
  return user.reply(result.data, result.status);
};

const chooseWorkspace: ActionHandler = async ({ body, request }) => {
  const user = localUser(request);
  const initial = await resolveWorkspace(user.id, body.binding);
  try {
    const path = await pickWindowsFolder(initial, request.signal);
    return user.reply(path ? { binding: await registerWorkspace(user.id, path) } : { cancelled: true });
  } catch (error) {
    if (error instanceof FolderPickerError) return user.reply({ error: error.message }, error.status);
    throw error;
  }
};

const searchStandards: ActionHandler = async (context) => {
  const { body, request } = context;
  if (!["cad", "wps", "all"].includes(body.kind) || typeof body.query !== "string" ||
      !body.query.trim() || body.query.length > 1500) return invalid();
  const result = await callLocalAgent("/standards", { kind: body.kind, query: body.query }, request.signal);
  return respond(result.data, result.status);
};

const searchComponents: ActionHandler = async (context) => {
  const { body, request } = context;
  if (typeof body.query !== "string" || body.query.length > 100) return invalid();
  const user = localUser(request);
  const result = await callLocalAgent("/components", { user_id: user.id, query: body.query }, request.signal);
  return user.reply(result.data, result.status);
};

const validateComponents: ActionHandler = async ({ body, request }) => {
  const user = localUser(request);
  const project = body.binding ? await resolveWorkspace(user.id, body.binding) : null;
  if ((body.binding || body.library === "project") && !project) return user.reply({ error: "请先绑定项目文件夹。" }, 404);
  const result = await callLocalAgent("/component-validation", {
    user_id: user.id, project_path: project, library: body.library || null,
  }, request.signal);
  return user.reply(result.data, result.status);
};

const openOutput: ActionHandler = async (context) => {
  const { body, request } = context;
  if (typeof body.receipt !== "string") return invalid();
  const result = await callLocalAgent("/open-output", { receipt: body.receipt }, request.signal);
  return respond(result.data, result.status);
};

const cadResourceLibrary: ActionHandler = async ({ body, request }) => {
  if (!["components", "patterns", "styling"].includes(body.kind) ||
      !["choose", "reset"].includes(body.operation)) return invalid();
  const user = localUser(request);
  const result = await callLocalAgent("/cad-resource-library", {
    user_id: user.id, kind: body.kind, action: body.operation,
  }, request.signal);
  return user.reply(result.data, result.status);
};

export const ACTIONS: Record<string, ActionHandler> = {
  "web-reference": webReference,
  "delete-standard": deleteStandard,
  "cad-template-profile": saveTemplateProfile,
  "preferences": setPreferences,
  "cad-template": setTemplate,
  "output-folder": clearOutputFolder,
  "choose-output": forward("/choose-output", (_body, userId) => ({ user_id: userId })),
  "choose-workspace": chooseWorkspace,
  "open-output": openOutput,
  "standards": searchStandards,
  "components": searchComponents,
  "validate-components": validateComponents,
  "cad-resource-library": cadResourceLibrary,
};

// CAD 模板上传可配套档案。
export async function handleUpload(request: NextRequest): Promise<Response> {
  const form = await request.formData();
  const kind = form.get("kind");
  const file = form.get("file");
  if (kind === "components") {
    const metadata = form.get("metadata");
    if (!(file instanceof File) || !accepted(kind, file.name) || !file.size || file.size > maxBytes ||
        (metadata instanceof File && (metadata.name !== sidecarName(file.name) || !metadata.size || metadata.size > 1_000_000))) {
      return respond({ error: "请选择不超过 20 MB 的 DWG。元数据可选，文件名须为同名 .components.json，大小不超过 1 MB。" }, 400);
    }
    const user = localUser(request);
    const result = await callLocalAgent("/component-upload", { user_id: user.id, name: file.name,
      dwg: Buffer.from(await file.arrayBuffer()).toString("base64"),
      metadata: metadata instanceof File ? await metadata.text() : null,
    }, request.signal);
    return user.reply(result.data, result.status === 200 ? 201 : result.status);
  }
  const profileFile = form.get("profile");
  const root = typeof kind === "string" ? directory(kind) : undefined;
  if (!root || !(file instanceof File) || !accepted(String(kind), file.name) || !file.size || file.size > maxBytes ||
      (String(kind) === "cad-templates" && profileFile instanceof File &&
        (profileFile.name !== templateProfileName(file.name) || !profileFile.size || profileFile.size > 1_000_000))) {
    return respond({ error: "请选择类型正确且不超过 20 MB 的文件。" }, 400);
  }
  const bytes = Buffer.from(await file.arrayBuffer());
  if (String(kind) === "cad-templates" && !/^AC10\d{2}$/.test(bytes.toString("ascii", 0, 6))) {
    return respond({ error: "文件缺少有效的 AutoCAD 文件标记。" }, 400);
  }
  let profileBytes: Buffer | undefined;
  if (String(kind) === "cad-templates" && profileFile instanceof File) {
    let profile: unknown;
    try { profile = JSON.parse(await profileFile.text()); }
    catch { return respond({ error: "CAD 模板档案必须是有效的 JSON。" }, 400); }
    const errors = validateCadTemplateProfile(profile);
    if (errors.length) return respond({ error: "CAD 模板档案校验失败。", details: errors }, 400);
    profileBytes = Buffer.from(await profileFile.arrayBuffer());
  }
  await mkdir(root, { recursive: true });
  await writeFile(resolve(root, file.name), bytes, { flag: "wx" });
  if (profileBytes) {
    try {
      await writeFile(resolve(root, templateProfileName(file.name)), profileBytes, { flag: "wx" });
    } catch (error) { await unlink(resolve(root, file.name)).catch(() => undefined); throw error; }
  }
  return respond({ name: file.name }, 201);
}
