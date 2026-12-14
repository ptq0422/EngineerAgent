import { execFile } from "node:child_process";
import { lstat, mkdir, open, opendir, readFile, realpath, unlink } from "node:fs/promises";
import { extname, posix, relative, resolve, sep } from "node:path";
import { promisify } from "node:util";

const scanLimit = 700;
const previewLimit = 100_000_000;
const visible = (name: string) => name.length > 0 && !/^[.~]/u.test(name) && name.toLowerCase() !== "node_modules" &&
  !/[<>:"/\\|?*\x00-\x1f]|[. ]$/u.test(name) &&
  !/^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)/iu.test(name);
const runFile = promisify(execFile);

async function windowsHiddenEntries(directory: string) {
  if (process.platform !== "win32" || !process.env.SystemRoot) return new Set<string>();
  const shell = resolve(process.env.SystemRoot, "System32/WindowsPowerShell/v1.0/powershell.exe");
  const { stdout } = await runFile(shell, ["-NoProfile", "-NonInteractive", "-Command",
    "[Console]::OutputEncoding = [Text.UTF8Encoding]::new(); Get-ChildItem -LiteralPath $env:ENGINEER_WORKSPACE_LIST -Hidden -Name -ErrorAction Stop"],
  { encoding: "utf8", env: { ...process.env, ENGINEER_WORKSPACE_LIST: directory }, windowsHide: true, timeout: 5000 });
  return new Set(stdout.split(/\r?\n/u).map(name => name.toLowerCase()));
}

async function workspacePath(root: string, path: string) {
  const parts = path ? path.split("/") : [];
  if (parts.length > 64 || !parts.every(visible)) return null;
  const base = await realpath(root);
  const target = await realpath(resolve(base, ...parts));
  return relative(base, target) === parts.join(sep) ? target : null;
}

export async function listWorkspaceDirectory(root: string, path: string) {
  const target = await workspacePath(root, path);
  if (!target) return null;
  const hidden = await windowsHiddenEntries(target).catch(() => new Set<string>());
  const entries: { path: string; name: string; kind: "file" | "folder" }[] = [];
  for await (const entry of await opendir(target)) {
    if (!visible(entry.name) || hidden.has(entry.name.toLowerCase()) || !(entry.isFile() || entry.isDirectory())) continue;
    entries.push({ path: posix.join(path, entry.name), name: entry.name, kind: entry.isDirectory() ? "folder" : "file" });
  }
  return entries.sort((a, b) => a.kind === b.kind
    ? a.name.localeCompare(b.name, undefined, { numeric: true }) : a.kind === "folder" ? -1 : 1);
}

export async function listWorkspace(root: string) {
  const files: { path: string; name: string }[] = [];
  let visited = 0;
  let limited = false;
  async function scan(directory: string, prefix: string, depth: number) {
    if (depth > 8) { limited = true; return; }
    for await (const entry of await opendir(directory)) {
      if (++visited > scanLimit) { limited = true; break; }
      if (!visible(entry.name)) continue;
      const path = posix.join(prefix, entry.name);
      if (entry.isFile()) files.push({ path, name: entry.name });
      if (entry.isDirectory()) await scan(resolve(directory, entry.name), path, depth + 1).catch(error => {
        if (!["EACCES", "EPERM", "ENOENT"].includes(error.code)) throw error;
        limited = true;
      });
      if (visited > scanLimit) break;
    }
  }
  await scan(await realpath(root), "", 0);
  return { files: files.sort((a, b) => a.path.localeCompare(b.path, undefined, { numeric: true })), limited };
}

export async function resolveWorkspaceFile(root: string, path: string, maxBytes = previewLimit) {
  const file = path ? await workspacePath(root, path) : null;
  if (!file) return null;
  const info = await lstat(file);
  return info.isFile() && info.size <= maxBytes ? file : null;
}

export async function readWorkspaceFile(root: string, path: string, maxBytes = previewLimit) {
  const file = await resolveWorkspaceFile(root, path, maxBytes);
  return file ? await readFile(file) : null;
}

export async function archiveWorkspaceAttachment(root: string, name: string, bytes: Buffer,
  createRoot: boolean) {
  if (!visible(name) || name.length > 200) return null;
  if (createRoot) await mkdir(root, { recursive: true });
  const workspace = await workspacePath(root, "");
  if (!workspace) return null;
  const directory = "外部引用";
  await mkdir(resolve(workspace, directory)).catch(error => {
    if (error.code !== "EEXIST") throw error;
  });
  const target = await workspacePath(root, directory);
  if (!target) return null;
  const extension = extname(name);
  const stem = name.slice(0, name.length - extension.length);
  for (let attempt = 1; attempt <= 999; attempt++) {
    const candidate = attempt === 1 ? name : `${stem} (${attempt})${extension}`;
    const path = resolve(target, candidate);
    const existing = await lstat(path).catch(error => {
      if (error.code === "ENOENT") return null;
      throw error;
    });
    if (existing) {
      if (existing.isFile() && existing.size === bytes.length && (await readFile(path)).equals(bytes)) {
        return { path: posix.join(directory, candidate), copied: false };
      }
      continue;
    }
    const file = await open(path, "wx").catch(error => {
      if (error.code === "EEXIST") return null;
      throw error;
    });
    if (!file) {
      // Another import reserved this name. Try the next available name.
      continue;
    }
    try {
      try { await file.writeFile(bytes); }
      finally { await file.close(); }
    } catch (error) {
      await unlink(path).catch(() => undefined);
      throw error;
    }
    return { path: posix.join(directory, candidate), copied: true };
  }
  throw new Error("工作区存在过多同名附件。");
}
