// engineering 接口的共享常量与工具，供 route.ts 与 actions.ts 复用。
import { lstat, readFile, readdir } from "node:fs/promises";
import { extname, resolve } from "node:path";
import { templateTechnicalMetadata, validateCadTemplateProfile } from "../../lib/cad-library";

export const maxBytes = 20_000_000;
export const formats = new Set([".md", ".txt", ".docx", ".pdf", ".xlsx", ".csv", ".tsv", ".json", ".xml", ".log", ".rst"]);
export const units = new Set(["mm", "cm", "m", "in", "ft"]);
export const componentMetadataSuffix = ".components.json";
export const templateProfileSuffix = ".cad-template.json";

export const respond = (data: unknown, status = 200) => Response.json(data, {
  status, headers: { "Cache-Control": "no-store" },
});

const libraryFolders = { standards: ["standards", "cad"], design: ["design", "wps"] } as const;

export function libraryKind(kind: unknown) {
  if (kind === "standards" || kind === "cad") return "standards";
  if (kind === "design" || kind === "wps") return "design";
  return null;
}

export function libraryDirectories(kind: unknown) {
  const library = libraryKind(kind);
  return library ? libraryFolders[library].map(folder => resolve(process.env.ENGINEER_STANDARDS_ROOT || ".data/standards", folder)) : [];
}

export async function libraryFile(kind: string, name: string) {
  if (!accepted(kind, name)) return null;
  for (const folder of libraryDirectories(kind)) {
    const path = resolve(folder, name);
    const entry = await lstat(path).catch(error => error.code === "ENOENT" ? null : Promise.reject(error));
    if (entry?.isFile()) return { path, size: entry.size };
  }
  return null;
}

export function directory(kind: string | null) {
  if (kind === "components") return resolve(process.env.CAD_COMPONENT_ROOT || ".data/cad-components");
  if (kind === "cad-templates") return resolve(process.env.CAD_TEMPLATE_ROOT || ".data/cad-templates");
  return libraryDirectories(kind)[0];
}

export function accepted(kind: string | null, name: string) {
  const extension = extname(name).toLowerCase();
  return name.length > 0 && name.length <= 120 && !/^[ .]|[ .]$|[<>:"/\\|?*\x00-\x1f]/u.test(name) &&
    !/^(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)/iu.test(name) &&
    (kind === "components" ? extension === ".dwg" :
      kind === "cad-templates" ? [".dwt", ".dwg"].includes(extension) : formats.has(extension));
}

export function sidecarName(name: string) {
  return `${name.slice(0, -extname(name).length)}${componentMetadataSuffix}`;
}

export function templateProfileName(name: string) {
  return `${name.slice(0, -extname(name).length)}${templateProfileSuffix}`;
}

export async function readJson(path: string) {
  try { return JSON.parse((await readFile(path, "utf8")).replace(/^\uFEFF/u, "")); }
  catch (error) { return (error as NodeJS.ErrnoException).code === "ENOENT" ? null : { __error: "JSON 文件无法读取。" }; }
}

export async function listCadResources() {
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
  const templateEntries = await filesUnder(templateRoot);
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
  return { templates };
}
