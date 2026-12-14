export const inputLimit = 48_000;
export const contextCount = 8;
const textExtensions = /\.(?:txt|md|csv|tsv|json|xml|yaml|yml|toml|ini|log|html?|css|svg|js|jsx|ts|tsx|py|sql|dxf|c|h|cpp|hpp|java|rs|go|tex)$/i;
export const isDocumentAttachment = name => isVisualFile(name) || /\.xlsx$/i.test(name);
export const isVisualFile = name => /\.(?:pdf|docx|png|jpe?g|webp|gif|bmp|avif)$/i.test(name);

export function isTextFile(name) {
  return textExtensions.test(name) || /(?:^|\/)(README|Makefile|Dockerfile)$/i.test(name);
}

export function splitWorkspaceFileName(name) {
  const extensionStart = name.lastIndexOf(".");
  const hasExtension = extensionStart > 0 && extensionStart < name.length - 1;
  const stem = hasExtension ? name.slice(0, extensionStart) : name;
  const extension = hasExtension ? name.slice(extensionStart) : "";
  const dimensions = /\d+(?:\.\d+)?(?:\s*[×x*]\s*\d+(?:\.\d+)?)+(?:\s*(?:mm|cm|毫米|厘米))?[)）]?$/iu.exec(stem);
  const revision = /(?:v|rev|r|版本)[ ._-]?(?:\d+(?:[._-]\d+)*|[a-z]\d*)[)）]?$/iu.exec(stem);
  const number = /\d+(?:\.\d+)?(?:\s*(?:mm|cm|毫米|厘米))?[)）]?$/iu.exec(stem);
  const identifier = dimensions?.[0] ?? revision?.[0] ?? number?.[0] ?? "";
  const suffix = identifier.length > 4 ? stem.slice(-identifier.length) : Array.from(stem).slice(-4).join("");
  return [stem.slice(0, stem.length - suffix.length), suffix + extension];
}

export function usableContext(value) {
  const files = [];
  let remaining = inputLimit;
  if (Array.isArray(value)) for (const entry of value.slice(0, contextCount)) {
    if (typeof entry?.path !== "string" || entry.path.length > 1024 ||
        !(isTextFile(entry.path) || isDocumentAttachment(entry.path)) ||
        typeof entry.content !== "string") continue;
    const bytes = new TextEncoder().encode(entry.content).length;
    if (bytes > remaining) continue;
    remaining -= bytes;
    files.push({ path: entry.path, content: entry.content });
  }
  return files;
}

