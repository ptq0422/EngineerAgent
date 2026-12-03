import { createHash, randomUUID } from "node:crypto";
import { copyFile, mkdir, readFile, readdir, rename, stat, writeFile } from "node:fs/promises";
import { join, posix, resolve, win32 } from "node:path";

export const maxDocxBytes = 12_000_000;
export const docxType = "application/vnd.openxmlformats-officedocument.wordprocessingml.document";
export const isId = (id: string) => /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id);
const root = () => resolve(process.env.WPS_SHARE_LOCAL_ROOT || ".data/wps-shared");
const templatesRoot = () => resolve(process.env.WPS_TEMPLATE_ROOT || join(root(), "templates"));
const errorCode = (error: unknown) => (error as NodeJS.ErrnoException).code;
const folder = (kind: string, id: string) => {
  if (!isId(id)) throw new Error("无效的 ID。");
  return kind === "templates" ? join(templatesRoot(), id) : join(root(), kind, id);
};
type Template = { id: string; title: string; uploadedAt: string; size: number };
type Task = { id: string; templateId: string; title: string; instruction: string; createdAt: string; threadId?: string; templateDigest?: string };
async function readJson<T>(path: string): Promise<T> { return JSON.parse(await readFile(path, "utf8")); }

function validateDocx(bytes: Buffer) {
  if (bytes.length < 22 || bytes.length > maxDocxBytes || bytes.readUInt32LE(0) !== 0x04034b50) throw new Error("请上传有效的 DOCX（最大 12 MB）。");
  let end = bytes.length - 22;
  const first = Math.max(0, end - 65535);
  while (end >= first && (bytes.readUInt32LE(end) !== 0x06054b50 || end + 22 + bytes.readUInt16LE(end + 20) !== bytes.length)) end--;
  if (end < first) throw new Error("DOCX 压缩目录无效。");
  const count = bytes.readUInt16LE(end + 10);
  let offset = bytes.readUInt32LE(end + 16);
  if (count > 2000 || bytes.readUInt16LE(end + 4) || bytes.readUInt16LE(end + 6) ||
      offset + bytes.readUInt32LE(end + 12) !== end) throw new Error("DOCX 压缩目录超限或无效。");
  const entries = new Set<string>();
  let expanded = 0;
  for (let i = 0; i < count; i++) {
    if (offset + 46 > end || bytes.readUInt32LE(offset) !== 0x02014b50) throw new Error("DOCX 压缩目录无效。");
    const length = bytes.readUInt16LE(offset + 28);
    const next = offset + 46 + length + bytes.readUInt16LE(offset + 30) + bytes.readUInt16LE(offset + 32);
    if (next > end || bytes.readUInt16LE(offset + 8) & 1) throw new Error("不支持加密或损坏的 DOCX。");
    const name = bytes.toString("utf8", offset + 46, offset + 46 + length);
    if (entries.has(name) || /vbaProject|word\/(?:embeddings|activeX)\//i.test(name)) throw new Error("不支持含宏、活动对象或重复条目的 DOCX。");
    entries.add(name);
    expanded += bytes.readUInt32LE(offset + 24);
    if (expanded > 100_000_000) throw new Error("DOCX 解压体积超限。");
    offset = next;
  }
  if (offset !== end || !entries.has("[Content_Types].xml") || !entries.has("word/document.xml")) throw new Error("文件缺少 Word 文档结构。");
}

function paths(taskId: string) {
  const configured = process.env.WPS_SHARE_WINDOWS_ROOT;
  const windowsRoot = configured || (process.platform === "win32" ? root() : "");
  const containerRoot = process.env.WPS_SHARE_CONTAINER_ROOT || "/wps-shared";
  if (!/^(?:[A-Za-z]:[\\/]|\\\\[^\\]+\\[^\\]+)/.test(windowsRoot) || !containerRoot.startsWith("/")) {
    throw new Error("请配置 Windows 绝对共享路径和 Docker 容器绝对挂载路径。");
  }
  const parts = ["tasks", taskId, "document.docx"];
  return { windowsPath: win32.join(windowsRoot, ...parts), containerPath: posix.join(containerRoot, ...parts) };
}

export async function uploadTemplate(bytes: Buffer, title: string): Promise<Template> {
  validateDocx(bytes);
  const record = { id: randomUUID(), title, uploadedAt: new Date().toISOString(), size: bytes.length };
  const directory = folder("templates", record.id);
  await mkdir(directory, { recursive: true });
  await writeFile(join(directory, "source.docx"), bytes, { flag: "wx" });
  await writeFile(join(directory, "metadata.pending"), JSON.stringify(record), { flag: "wx" });
  await rename(join(directory, "metadata.pending"), join(directory, "metadata.json"));
  return record;
}

export async function listTemplates() {
  const names = await readdir(templatesRoot()).catch(error => {
    if (errorCode(error) === "ENOENT") return [] as string[];
    throw error;
  });
  const records = await Promise.all(names.filter(isId).map(id => readJson<Template>(
    join(folder("templates", id), "metadata.json")).catch(error => {
    if (errorCode(error) === "ENOENT") return null;
    throw error;
  })));
  return records.filter((item): item is Template => item !== null).sort((a, b) => b.uploadedAt.localeCompare(a.uploadedAt));
}

export async function createTask(templateId: string, instruction: string, threadId?: string) {
  const source = folder("templates", templateId);
  const template = await readJson<Template>(join(source, "metadata.json"));
  const templateBytes = await readFile(join(source, "source.docx"));
  const templateDigest = createHash("sha256").update(templateBytes).digest("hex");
  const task = { id: randomUUID(), templateId, threadId, templateDigest, title: template.title, instruction, createdAt: new Date().toISOString() };
  const mapped = paths(task.id);
  const directory = folder("tasks", task.id);
  await mkdir(directory, { recursive: true });
  await writeFile(join(directory, "document.docx"), templateBytes, { flag: "wx" });
  await writeFile(join(directory, "metadata.pending"), JSON.stringify(task), { flag: "wx" });
  await rename(join(directory, "metadata.pending"), join(directory, "metadata.json"));
  return { ...task, ...mapped, status: "ready" };
}

export async function getTask(id: string) {
  const directory = folder("tasks", id);
  const metadata = await readJson<Task>(join(directory, "metadata.json"));
  const record = await readFile(join(directory, "completed"), "utf8").catch(error => {
    if (errorCode(error) === "ENOENT") return null;
    throw error;
  });
  const completion = record?.startsWith("{") ? JSON.parse(record) : { completedAt: record };
  const { completedAt, savedPath, saveError, outputReceipt, verified, preview } = completion;
  return { ...metadata, ...paths(id), completedAt, status: completedAt ? "completed" : "ready",
    download: completedAt ? `/api/wps-library?file=${id}` : null,
    previewUrl: preview ? `/api/wps-library?preview=${id}` : undefined, savedPath, saveError, outputReceipt, verified };
}

export async function completeTask(id: string, result = {}) {
  const task = await getTask(id);
  const directory = folder("tasks", id);
  const file = join(directory, "document.docx");
  if ((await stat(file)).size > maxDocxBytes) throw new Error("生成的文件超过 12 MB。");
  validateDocx(await readFile(file));
  if (!task.completedAt) {
    const pending = join(directory, `complete-${randomUUID()}.pending`);
    await writeFile(pending, JSON.stringify({ ...result, completedAt: new Date().toISOString() }), { flag: "wx" });
    await rename(pending, join(directory, "completed"));
  }
  return getTask(id);
}

export async function previewTask(id: string) {
  if (!(await getTask(id)).previewUrl) return null;
  return readFile(join(folder("tasks", id), "preview.pdf"));
}

export async function downloadTask(id: string) {
  if (!(await getTask(id)).completedAt) return null;
  return readFile(join(folder("tasks", id), "document.docx"));
}
