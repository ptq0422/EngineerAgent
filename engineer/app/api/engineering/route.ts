import { lstat, readFile, readdir } from "node:fs/promises";
import { resolve } from "node:path";
import { createHash } from "node:crypto";
import { NextRequest } from "next/server";
import { callLocalAgent, localRequest, localUser, requestFilePreview } from "../../lib/local-agent";
import { listWorkspaceDirectory, readWorkspaceFile, resolveWorkspaceFile } from "../../lib/workspace-catalog";
import { resolveWorkspace } from "../../lib/workspace-binding";
import { ACTIONS, handleUpload } from "./actions";
import { accepted, directory, libraryDirectories, libraryFile, libraryKind, listCadResources, maxBytes, respond } from "./shared";

export async function GET(request: NextRequest) {
  if (!localRequest(request)) return respond({ error: "请从本机工程工作台访问。" }, 403);
  const action = request.nextUrl.searchParams.get("action");
  if (action === "components" || action === "project-components") {
    const user = localUser(request);
    const params = request.nextUrl.searchParams;
    const binding = params.get("binding");
    const project = binding ? await resolveWorkspace(user.id, binding) : null;
    const library = action === "project-components" ? "project" : params.get("library");
    if ((binding || library === "project") && !project) return user.reply({ error: "请先绑定项目文件夹。" }, 404);
    const result = await callLocalAgent("/components", {
      user_id: user.id, project_path: project, library, query: params.get("query") || "",
      include_previews: params.get("previews") === "1",
      offset: Number(params.get("offset") || 0),
    }, request.signal);
    return user.reply(result.data, result.status);
  }
  if (request.nextUrl.searchParams.get("action") === "solidworks-tools") {
    const user = localUser(request);
    const result = await callLocalAgent("/solidworks-tools", {}, request.signal);
    return user.reply(result.data, result.status);
  }
  if (request.nextUrl.searchParams.get("action") === "workspace") {
    const user = localUser(request);
    const binding = request.nextUrl.searchParams.get("binding");
    const thread = request.nextUrl.searchParams.get("thread");
    const preferences = binding ? null : await callLocalAgent("/preferences", { user_id: user.id, thread_id: thread }, request.signal);
    const defaultOutputFolder = preferences?.data.defaultOutputFolder;
    const outputFolder = binding ? await resolveWorkspace(user.id, binding) : preferences?.data.conversationFolder;
    if (binding && !outputFolder) return user.reply({ error: "工作区绑定不可用，请重新选择文件夹。" }, 404);
    const file = request.nextUrl.searchParams.get("file");
    const directoryPath = request.nextUrl.searchParams.get("directory") ?? "";
    if (!outputFolder) return file === null ? user.reply({ defaultOutputFolder, files: [] }) : respond({ error: "请先选择工作区。" }, 404);
    const workspaceId = createHash("sha256").update(outputFolder).digest("hex");
    try {
      if (file === null) {
        const files = await listWorkspaceDirectory(outputFolder, directoryPath).catch(error => {
          if (error.code === "ENOENT" || error.code === "ENOTDIR") return !directoryPath && !binding ? [] : null;
          throw error;
        });
        return files ? user.reply({ outputFolder, defaultOutputFolder, workspaceId, files })
          : user.reply({ error: "找不到此文件夹，请返回上一级。" }, 404);
      }
      if (request.nextUrl.searchParams.get("workspaceId") !== workspaceId) return respond({ error: "工作区已更换，请刷新列表。" }, 409);
      const preview = request.nextUrl.searchParams.get("preview") === "1";
      const kind = file.split(".").at(-1)?.toLowerCase();
      if (preview && (kind === "sldprt" || kind === "sldasm" || kind === "slddrw")) {
        const source = await resolveWorkspaceFile(outputFolder, file);
        if (source) return requestFilePreview(source, kind, request.nextUrl.searchParams.get("page"), request.signal);
        return respond({ error: "找不到可预览的 SolidWorks 文件。" }, 404);
      }
      const bytes = await readWorkspaceFile(outputFolder, file);
      if (bytes && preview) {
        if (kind && ["step", "stp", "docx", "xlsx", "pdf"].includes(kind)) {
          return requestFilePreview(bytes, kind, request.nextUrl.searchParams.get(kind === "pdf" ? "page" : "sheet"), request.signal);
        }
        return respond({ error: "此文件类型无需转换预览。" }, 415);
      }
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
  if (request.nextUrl.searchParams.get("action") === "cad-resource-library") {
    const user = localUser(request);
    const result = await callLocalAgent("/cad-resource-library", { user_id: user.id }, request.signal);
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
      const path = libraryKind(kind) ? (await libraryFile(kind!, name))?.path : resolve(root, name);
      const entry = path && await lstat(path);
      if (!entry || !entry.isFile() || entry.size > maxBytes) return respond({ error: "找不到可下载的资料。" }, 404);
      const bytes = await readFile(path);
      return new Response(new Uint8Array(bytes), { headers: {
        "Content-Type": "application/octet-stream", "X-Content-Type-Options": "nosniff",
        "Content-Disposition": `attachment; filename*=UTF-8''${encodeURIComponent(name).replace(/[!'()*]/g,
          char => `%${char.charCodeAt(0).toString(16)}`)}`,
        "Cache-Control": "no-store",
      } });
    }
    const folders = libraryKind(kind) ? libraryDirectories(kind) : [root];
    const groups = await Promise.all(folders.map(folder => readdir(folder, { withFileTypes: true }).catch(error => {
      if (error.code === "ENOENT") return [];
      throw error;
    })));
    const names = new Map<string, string>();
    for (const entry of groups.flat()) {
      if (entry.isFile() && accepted(kind, entry.name) && !names.has(entry.name.toLowerCase())) {
        names.set(entry.name.toLowerCase(), entry.name);
      }
    }
    return respond({ files: [...names.values()].sort((a, b) => a.localeCompare(b, "zh-CN")) });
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
      return await handleUpload(request);
    }
    const body = await request.json();
    const handler = ACTIONS[body.action];
    if (!handler) return respond({ error: "请求参数无效。" }, 400);
    return await handler({ body, request });
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "EEXIST") {
      return respond({ error: "同名文件已存在，请先给新文件改名。" }, 409);
    }
    return respond({ error: "无法保存本机资料，请检查文件或目录权限。" }, 400);
  }
}
