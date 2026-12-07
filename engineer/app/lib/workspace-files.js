export const inputLimit = 48_000;
export const contextCount = 8;
const textExtensions = /\.(?:txt|md|csv|tsv|json|xml|yaml|yml|toml|ini|log|html?|css|svg|js|jsx|ts|tsx|py|sql|dxf|c|h|cpp|hpp|java|rs|go|tex)$/i;
export const isDocumentAttachment = name => /\.(?:pdf|docx|xlsx|png|jpe?g|webp)$/i.test(name);

export function isTextFile(name) {
  return textExtensions.test(name) || /(?:^|\/)(README|Makefile|Dockerfile)$/i.test(name);
}

export function usableContext(value) {
  const files = [];
  let remaining = inputLimit;
  if (Array.isArray(value)) for (const entry of value.slice(0, contextCount)) {
    if (typeof entry?.path !== "string" || entry.path.length > 1024 ||
        !(isTextFile(entry.path) || (entry.path.startsWith("上传/") && isDocumentAttachment(entry.path))) ||
        typeof entry.content !== "string") continue;
    const bytes = new TextEncoder().encode(entry.content).length;
    if (bytes > remaining) continue;
    remaining -= bytes;
    files.push({ path: entry.path, content: entry.content });
  }
  return files;
}

