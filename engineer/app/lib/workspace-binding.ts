import { randomUUID } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { isId } from "./wps-library";

// The caller supplies a folder chosen locally or created under the output root.
export async function registerWorkspace(userId: string, path: string) {
  const id = randomUUID();
  const dir = resolve(".data/workspace-bindings", userId);
  await mkdir(dir, { recursive: true });
  await writeFile(resolve(dir, id), path, { encoding: "utf8", flag: "wx" });
  return { id, path };
}

export async function resolveWorkspace(userId: string, id: unknown) {
  if (typeof id !== "string" || !isId(id) || !isId(userId)) return null;
  return readFile(resolve(".data/workspace-bindings", userId, id), "utf8").catch(error => {
    if (error.code === "ENOENT") return null;
    throw error;
  });
}
