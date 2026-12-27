import { mkdir, readFile, stat, writeFile } from "node:fs/promises";
import { homedir } from "node:os";
import { isAbsolute, relative, resolve } from "node:path";
import { callLocalAgent } from "../../lib/local-agent";
import { resolveWorkspace } from "../../lib/workspace-binding";
import { listWorkspaceDirectory, resolveWorkspaceFile } from "../../lib/workspace-catalog";
import { pickWindowsFolder } from "../../lib/windows-folder-picker";
import { isReference } from "../../live/formats.mjs";

const fallback = resolve(homedir(), "Documents", "EngineerAgentTemp");
const config = user => resolve(".data/live-settings", user.id + ".json");

export async function locationSettings(user, action, signal) {
  const file = config(user);
  let path = await readFile(file, "utf8").then(JSON.parse).catch(() => "");
  if (action === "choose" || action === "reset") {
    const chosen = action === "choose" ? await pickWindowsFolder(path || fallback, signal) : "";
    if (chosen === null) return user.reply({ cancelled: true });
    path = chosen;
    await mkdir(resolve(".data/live-settings"), { recursive: true });
    await writeFile(file, JSON.stringify(path));
  }
  return { folder: path || fallback, custom: !!path };
}

export async function liveLocation(user, body, signal) {
  const { binding, thread, source, task, part, directory = "" } = body.context || {};
  let root;
  if (binding) {
    root = await resolveWorkspace(user.id, binding);
    if (!root) throw new Error("当前对话的工程文件夹不可用");
  } else if (thread) {
    const result = await callLocalAgent("/preferences", { user_id: user.id, thread_id: thread }, signal);
    const folder = result.data.conversationFolder;
    if (folder && (await stat(folder).catch(() => null))?.isDirectory()) root = folder;
  }
  if (!root) root = (await locationSettings(user)).folder;
  await mkdir(root, { recursive: true });
  if (body.action === "files") {
    const files = await listWorkspaceDirectory(root, directory);
    if (!files) throw new Error("文件夹不可用");
    return { directory: root, files };
  }
  if (body.action === "reference") {
    const path = body.path;
    if (typeof path !== "string" || !isReference(path))
      throw new Error("不支持此参考资料格式");
    const file = await resolveWorkspaceFile(root, path, 20_000_000);
    if (!file) throw new Error("文件不可用或超过 20 MB");
    return readFile(file);
  }
  if (task) return { directory: root, task, thread, part, filename: source };
  if (!source) return { directory: root, thread };
  const path = isAbsolute(source) ? relative(root, source).replaceAll("\\", "/") : source;
  const file = await resolveWorkspaceFile(root, path, 512 * 1024 * 1024);
  if (!file || !/\.sldprt$/i.test(file)) throw new Error("当前仅支持编辑 SolidWorks 零件文件");
  return { directory: root, source: file, thread };
}
