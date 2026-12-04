import { lstat, mkdir, readFile, readdir, rename, unlink, writeFile } from "node:fs/promises";
import { extname, resolve } from "node:path";
import { createHash, randomUUID } from "node:crypto";
import { NextRequest } from "next/server";
import { templateTechnicalMetadata, validateCadTemplateProfile, validateComponentMetadata } from "../../cad-library";
import { callLocalAgent, localRequest, localUser } from "../../local-agent";
import { listWorkspace, readWorkspaceFile } from "../../workspace-catalog";
import { registerWorkspace, resolveWorkspace } from "../../workspace-binding";
import { FolderPickerError, pickWindowsFolder } from "../../windows-folder-picker";

const maxBytes = 20_000_000;
const formats = new Set([".md", ".txt", ".docx", ".pdf", ".xlsx"]);
const units = new Set(["mm", "cm", "m", "in", "ft"]);
const componentMetadataSuffix = ".components.json";
const templateProfileSuffix = ".cad-template.json";
const respond = (data: unknown, status = 200) => Response.json(data, {
  status, headers: { "Cache-Control": "no-store" },
});

function directory(kind: string | null) {
  if (kind === "components") return resolve(process.env.CAD_COMPONENT_ROOT || ".data/cad-components");
  if (kind === "cad-templates") return resolve(process.env.CAD_TEMPLATE_ROOT || ".data/cad-templates");
  if (kind === "cad" || kind === "wps") {
    return resolve(process.env.ENGINEER_STANDARDS_ROOT || ".data/standards", kind);
  }
}

function accepted(kind: string | null, name: string) {
  const extension = extname(name).toLowerCase();
  return name.length > 0 && name.length <= 120 && !/^[ .]|[ .]$|[<>:"/\\|?*\x00-\x1f]/u.test(name) &&
    !/^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)/iu.test(name) &&
    (kind === "components" ? extension === ".dwg" :
      kind === "cad-templates" ? [".dwt", ".dwg"].includes(extension) : kind === "cad" || formats.has(extension));
}

function sidecarName(name: string) {
  return `${name.slice(0, -extname(name).length)}${componentMetadataSuffix}`;
}

function templateProfileName(name: string) {
  return `${name.slice(0, -extname(name).length)}${templateProfileSuffix}`;
}

async function readJson(path: string) {
  try { return JSON.parse((await readFile(path, "utf8")).replace(/^\uFEFF/u, "")); }
  catch (error) { return (error as NodeJS.ErrnoException).code === "ENOENT" ? null : { __error: "JSON 文件无法读取。" }; }
}

async function listCadResources() {
  const componentRoot = directory("components")!;
  const templateRoot = directory("cad-templates")!;
  async function filesUnder(root: string) {
    const result: string[] = [];
    async function visit(directoryPath: string, prefix = "") {
      const entries = await readdir(directoryPath, { withFileTypes: true }).catch(error => error.code === "ENOENT" ? [] : Promise.reject(error));
      for (const entry of entries) {
        const relativeName = prefix ? `${prefix}/${entry.name}` : entry.name;
        if (entry.isDirectory()) await visit(resolve(directoryPath, entry.name), relativeName);
        else if (entry.isFile()) result.push(relativeName);
      }
    }
    await visit(root);
    return result;
  }
  const [componentEntries, templateEntries] = await Promise.all([filesUnder(componentRoot), filesUnder(templateRoot)]);
  const components = [];
  for (const entry of componentEntries) {
    if (extname(entry).toLowerCase() !== ".dwg") continue;
    const metadataName = sidecarName(entry);
    const metadata = await readJson(resolve(componentRoot, metadataName));
    const metadataErrors = metadata === null ? [] : metadata?.__error ? [metadata.__error] : validateComponentMetadata(metadata);
    components.push({ name: entry, metadataName, metadataPresent: metadata !== null,
      metadataValid: metadata !== null && metadataErrors.length === 0, metadataErrors });
  }
  const templates = [];
  for (const entry of templateEntries) {
    if (![".dwt", ".dwg"].includes(extname(entry).toLowerCase())) continue;
    const bytes = await readFile(resolve(templateRoot, entry));
    const profile = await readJson(resolve(templateRoot, templateProfileName(entry)));
    const profileErrors = profile === null ? [] : profile?.__error ? [profile.__error] : validateCadTemplateProfile(profile);
    templates.push({ ...templateTechnicalMetadata(entry, bytes, profile),
      profileName: templateProfileName(entry), profilePresent: profile !== null,
      profileErrors });
  }
  return { components, templates };
}

export async function GET(request: NextRequest) {
  if (!localRequest(request)) return respond({ error: "请从本机工程工作台访问。" }, 403);
  if (request.nextUrl.searchParams.get("action") === "workspace") {
    const user = localUser(request);
    const binding = request.nextUrl.searchParams.get("binding");
    const thread = request.nextUrl.searchParams.get("thread");
    const preferences = binding ? null : await callLocalAgent("/preferences", { user_id: user.id, thread_id: thread }, request.signal);
    const defaultOutputFolder = preferences?.data.defaultOutputFolder;
    const outputFolder = binding ? await resolveWorkspace(user.id, binding) : preferences?.data.conversationFolder;
    if (binding && !outputFolder) return user.reply({ error: "工作区绑定不可用，请重新选择文件夹。" }, 404);
    const file = request.nextUrl.searchParams.get("file");
    if (!outputFolder) return file === null ? user.reply({ defaultOutputFolder, files: [] }) : respond({ error: "请先选择工作区。" }, 404);
    const workspaceId = createHash("sha256").update(outputFolder).digest("hex");
    try {
      if (file === null) return user.reply({ outputFolder, defaultOutputFolder, workspaceId, ...await listWorkspace(outputFolder).catch(error => {
        if (!binding && error.code === "ENOENT") return { files: [], limited: false };
        throw error;
      }) });
      if (request.nextUrl.searchParams.get("workspaceId") !== workspaceId) return respond({ error: "工作区已更换，请刷新列表。" }, 409);
      const bytes = await readWorkspaceFile(outputFolder, file);
      if (bytes) return new Response(new Uint8Array(bytes), { headers: { "Content-Type": "application/octet-stream",
        "Content-Disposition": "attachment", "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store" } });
    } catch {
      if (file === null) return user.reply({ outputFolder, defaultOutputFolder, files: [], error: "无法读取工作区，请检查文件夹权限。" });
    }
    return respond({ error: "无法读取该工作区文件，文件可能已移动或超过预览大小上限。" }, 404);
  }
  const name = request.nextUrl.searchParams.get("name");
  if (name === null && request.nextUrl.searchParams.get("action") === "preferences") {
    const user = localUser(request);
    const result = await callLocalAgent("/preferences", { user_id: user.id }, request.signal);
    return user.reply(result.data, result.status);
  }
  if (request.nextUrl.searchParams.get("action") === "cad-resources") {
    try { return respond(await listCadResources()); }
    catch { return respond({ error: "无法读取 CAD 资源库。" }, 500); }
  }
  const kind = request.nextUrl.searchParams.get("kind");
  const root = directory(kind);
  if (!root) return respond({ error: "请选择资料类别。" }, 400);
  try {
    if (name !== null) {
      if (!accepted(kind, name)) return respond({ error: "找不到资料。" }, 404);
      const path = resolve(root, name);
      const entry = await lstat(path);
      if (!entry.isFile() || entry.size > maxBytes) return respond({ error: "找不到可下载的资料。" }, 404);
      const bytes = await readFile(path);
      return new Response(new Uint8Array(bytes), { headers: {
        "Content-Type": "application/octet-stream", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(name).replace(/[!'()*]/g,
          char => `%${char.charCodeAt(0).toString(16)}`)}`,
        "Cache-Control": "no-store",
      } });
    }
    const files = await readdir(root, { withFileTypes: true }).catch(error => {
      if (error.code === "ENOENT") return [];
      throw error;
    });
    return respond({ files: files.filter(entry => entry.isFile() && accepted(kind, entry.name))
      .map(entry => entry.name).sort((a, b) => a.localeCompare(b, "zh-CN")) });
  } catch (error) {
    return respond({ error: "无法读取本机资料。" }, (error as NodeJS.ErrnoException).code === "ENOENT" ? 404 : 500);
  }
}

export async function POST(request: NextRequest) {
  if (!localRequest(request)) return respond({ error: "请从本机工程工作台访问。" }, 403);
  if (Number(request.headers.get("content-length")) > maxBytes + 1_080_000) {
    return respond({ error: "文件超过 20 MB。" }, 413);
  }
  try {
    if (request.headers.get("content-type")?.includes("multipart/form-data")) {
      const form = await request.formData();
      const kind = form.get("kind");
      const file = form.get("file");
      const metadataFile = form.get("metadata");
      const profileFile = form.get("profile");
      const root = typeof kind === "string" ? directory(kind) : undefined;
      const componentUpload = String(kind) === "components";
      if (!root || !(file instanceof File) || !accepted(String(kind), file.name) || !file.size || file.size > maxBytes ||
          (componentUpload && (!(metadataFile instanceof File) || metadataFile.name !== sidecarName(file.name) ||
            !metadataFile.size || metadataFile.size > maxBytes)) ||
          (String(kind) === "cad-templates" && profileFile instanceof File &&
            (profileFile.name !== templateProfileName(file.name) || !profileFile.size || profileFile.size > 1_000_000))) {
        return respond({ error: "请选择类型正确且不超过 20 MB 的文件。" }, 400);
      }
      const bytes = Buffer.from(await file.arrayBuffer());
      if (["components", "cad-templates"].includes(String(kind)) && !/^AC10\d{2}$/.test(bytes.toString("ascii", 0, 6))) {
        return respond({ error: "文件缺少有效的 AutoCAD 文件标记。" }, 400);
      }
      if (componentUpload) {
        if (!(metadataFile instanceof File)) return respond({ error: "组件元数据文件缺失。" }, 400);
        let metadata: unknown;
        try { metadata = JSON.parse(await metadataFile.text()); }
        catch { return respond({ error: "组件元数据必须是有效的 JSON。" }, 400); }
        const errors = validateComponentMetadata(metadata);
        if (errors.length) return respond({ error: "组件元数据校验失败。", details: errors }, 400);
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
      const sidecar = componentUpload ? sidecarName(file.name) : profileBytes ? templateProfileName(file.name) : undefined;
      if (sidecar) {
        try {
          const sidecarBytes = componentUpload && metadataFile instanceof File
            ? Buffer.from(await metadataFile.arrayBuffer()) : profileBytes!;
          await writeFile(resolve(root, sidecar), sidecarBytes, { flag: "wx" });
        } catch (error) { await unlink(resolve(root, file.name)).catch(() => undefined); throw error; }
      }
      return respond({ name: file.name, metadataName: componentUpload ? sidecarName(file.name) : undefined }, 201);
    }
    const body = await request.json();
    if (body.action === "web-reference" && typeof body.referenceId === "string" &&
        /^[0-9a-f]{32}$/.test(body.referenceId) && typeof body.add === "boolean") {
      const user = localUser(request);
      const result = await callLocalAgent("/web-reference", { user_id: user.id, reference_id: body.referenceId, add: body.add }, request.signal);
      return user.reply(result.data, result.status);
    }
    if (body.action === "delete-standard" && typeof body.name === "string" && accepted("cad", body.name)) {
      const path = resolve(directory("cad")!, body.name);
      const entry = await lstat(path).catch(error => {
        if (error.code === "ENOENT") return null;
        throw error;
      });
      if (!entry?.isFile()) return respond({ error: "找不到该规范文件。" }, 404);
      await unlink(path);
      return respond({ deleted: body.name });
    }
    if (body.action === "cad-template-profile" && typeof body.template === "string" && accepted("cad-templates", body.template)) {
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
    }
    if (body.action === "preferences" && units.has(body.unit)) {
      const user = localUser(request);
      const result = await callLocalAgent("/preferences", { user_id: user.id, unit: body.unit }, request.signal);
      return user.reply(result.data, result.status);
    }
    if (body.action === "cad-template" && typeof body.template === "string" &&
        (body.template === "" || accepted("cad-templates", body.template))) {
      const user = localUser(request);
      const result = await callLocalAgent("/preferences", { user_id: user.id, template: body.template }, request.signal);
      return user.reply(result.data, result.status);
    }
    if (body.action === "output-folder" && body.folder === "") {
      const user = localUser(request);
      const result = await callLocalAgent("/preferences", { user_id: user.id, output_folder: body.folder }, request.signal);
      return user.reply(result.data, result.status);
    }
    if (body.action === "choose-output") {
      const user = localUser(request);
      const result = await callLocalAgent("/choose-output", { user_id: user.id }, request.signal);
      return user.reply(result.data, result.status);
    }
    if (body.action === "choose-workspace") {
      const user = localUser(request);
      const initial = await resolveWorkspace(user.id, body.binding);
      try {
        const path = await pickWindowsFolder(initial, request.signal);
        return user.reply(path ? { binding: await registerWorkspace(user.id, path) } : { cancelled: true });
      } catch (error) {
        if (error instanceof FolderPickerError) return user.reply({ error: error.message }, error.status);
        throw error;
      }
    }
    if (body.action === "open-output" && typeof body.receipt === "string") {
      const result = await callLocalAgent("/open-output", { receipt: body.receipt }, request.signal);
      return respond(result.data, result.status);
    }
    if (body.action === "standards" && ["cad", "wps", "all"].includes(body.kind) &&
        typeof body.query === "string" && body.query.trim() && body.query.length <= 1500) {
      const result = await callLocalAgent("/standards", { kind: body.kind, query: body.query }, request.signal);
      return respond(result.data, result.status);
    }
    if (body.action === "components" && typeof body.query === "string" && body.query.length <= 100) {
      const result = await callLocalAgent("/components", { query: body.query }, request.signal);
      return respond(result.data, result.status);
    }
    if (body.action === "validate-components") {
      const result = await callLocalAgent("/component-validation", {}, request.signal);
      return respond(result.data, result.status);
    }
    return respond({ error: "请求参数无效。" }, 400);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "EEXIST") {
      return respond({ error: "同名文件已存在，请先给新文件改名。" }, 409);
    }
    return respond({ error: "无法保存本机资料，请检查文件或目录权限。" }, 400);
  }
}
