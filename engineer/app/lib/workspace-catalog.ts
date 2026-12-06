import { lstat, opendir, readFile, realpath } from "node:fs/promises";
import { posix, relative, resolve, sep } from "node:path";

const scanLimit = 700;
const previewLimit = 100_000_000;
const visible = (name: string) => name.length > 0 && !name.startsWith(".") && name.toLowerCase() !== "node_modules" &&
  !/[<>:"/\\|?*\x00-\x1f]|[. ]$/u.test(name) &&
  !/^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)/iu.test(name);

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

export async function readWorkspaceFile(root: string, path: string, maxBytes = previewLimit) {
  const parts = path.split("/");
  if (parts.length > 9 || !parts.every(visible)) return null;
  const parent = await realpath(root);
  const file = await realpath(resolve(parent, ...parts));
  const contained = relative(parent, file);
  if (contained !== parts.join(sep)) return null;
  const info = await lstat(file);
  return info.isFile() && info.size <= maxBytes ? await readFile(file) : null;
}
