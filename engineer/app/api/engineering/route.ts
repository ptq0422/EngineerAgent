import { lstat, mkdir, readFile, readdir, unlink, writeFile } from "node:fs/promises";
import { extname, resolve } from "node:path";
import { createHash } from "node:crypto";
import { NextRequest } from "next/server";
import { callLocalAgent, localRequest, localUser } from "../../local-agent";
import { listWorkspace, readWorkspaceFile } from "../../workspace-catalog";
import { registerWorkspace, resolveWorkspace } from "../../workspace-binding";
import { FolderPickerError, pickWindowsFolder } from "../../windows-folder-picker";

const maxBytes = 20_000_000;
const formats = new Set([".md", ".txt", ".docx", ".pdf", ".xlsx"]);
const units = new Set(["mm", "cm", "m", "in", "ft"]);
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
  if (Number(request.headers.get("content-length")) > maxBytes + 80_000) {
    return respond({ error: "文件超过 20 MB。" }, 413);
  }
  try {
    if (request.headers.get("content-type")?.includes("multipart/form-data")) {
      const form = await request.formData();
      const kind = form.get("kind");
      const file = form.get("file");
      const root = typeof kind === "string" ? directory(kind) : undefined;
      if (!root || !(file instanceof File) || !accepted(String(kind), file.name) || !file.size || file.size > maxBytes) {
        return respond({ error: "请选择类型正确且不超过 20 MB 的文件。" }, 400);
      }
      const bytes = Buffer.from(await file.arrayBuffer());
      if (["components", "cad-templates"].includes(String(kind)) && !/^AC10\d{2}$/.test(bytes.toString("ascii", 0, 6))) {
        return respond({ error: "文件缺少有效的 AutoCAD 文件标记。" }, 400);
      }
      await mkdir(root, { recursive: true });
      await writeFile(resolve(root, file.name), bytes, { flag: "wx" });
      return respond({ name: file.name }, 201);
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
    return respond({ error: "请求参数无效。" }, 400);
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "EEXIST") {
      return respond({ error: "同名文件已存在，请先给新文件改名。" }, 409);
    }
    return respond({ error: "无法保存本机资料，请检查文件或目录权限。" }, 400);
  }
}
