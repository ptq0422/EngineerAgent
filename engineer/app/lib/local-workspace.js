import { contextCount, inputLimit, isTextFile } from "./workspace-files";

export const conversationsKey = "engineering-chat:conversations";

export function conversationScope(state, threadId = state?.current) {
  const thread = state?.list?.find(item => item.id === threadId);
  const project = state?.projects?.find(item => item.id === thread?.projectId);
  return { thread, project, binding: thread?.binding ?? project?.binding };
}

export async function workspaceRequest(action, binding, thread, directory) {
  const query = new URLSearchParams({ action: "workspace", ...(binding && { binding }), ...(thread && { thread }), ...(directory && { directory }) });
  const response = await fetch(action ? "/api/engineering" : `/api/engineering?${query}`, action ? {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ action, binding, ...(action === "output-folder" && { folder: "" }) }),
  } : undefined);
  const data = await response.json().catch(() => null);
  if (response.status === 404 && (!data?.error || /^not\s*found$/i.test(data.error))) {
    throw new Error("当前网页版本缺少工作区接口，请刷新或打开新版工程工作台。");
  }
  if (!response.ok || !data) throw new Error(data?.error ?? "工作区服务未返回有效结果，请刷新后重试。");
  return data;
}

export function workspaceEntry(path, workspaceId, binding, thread) {
  const query = new URLSearchParams({ action: "workspace", file: path, workspaceId, ...(binding && { binding }), ...(thread && { thread }) });
  const url = `/api/engineering?${query}`;
  const name = path.split("/").at(-1);
  return {
    name, path, kind: "file",
    previewUrl: url + "&preview=1",
    async getFile(signal) {
      const response = await fetch(url, { signal });
      if (!response.ok) throw new Error("无法读取工作区文件，请刷新列表后重试。");
      return new File([await response.blob()], name);
    },
  };
}

export function workspaceEntries({ files, workspaceId }, binding, thread) {
  return files.map(entry => {
    const query = new URLSearchParams({ action: "workspace", file: entry.path, workspaceId, ...(binding && { binding }), ...(thread && { thread }) });
    const url = `/api/engineering?${query}`;
    return {
      ...entry,
      previewUrl: url + "&preview=1",
      async getFile(signal) {
        const response = await fetch(url, { signal });
        if (!response.ok) {
          const result = await response.json().catch(() => null);
          throw new Error(typeof result?.error === "string" && result.error.trim()
            ? result.error : "请刷新工作区文件列表后重试。");
        }
        return new File([await response.blob()], entry.name);
      },
    };
  });
}

export async function readContext(entries, signal) {
  const files = [];
  let remaining = inputLimit;
  for (const entry of entries.slice(0, contextCount)) {
    try {
      signal?.throwIfAborted();
      const file = await entry.getFile(signal);
      if (!isTextFile(entry.path)) throw new Error("只能读取文本文件作为工作区上下文。");
      if (file.size > remaining) throw new Error("选中的文本超过本次读取上限，请减少所选文件后重试。");
      const bytes = await file.arrayBuffer();
      let content;
      try { content = new TextDecoder("utf-8", { fatal: true }).decode(bytes); }
      catch { throw new Error("请先将文件转换为 UTF-8。"); }
      files.push({ path: entry.path, content });
      remaining -= bytes.byteLength;
    } catch (error) {
      if (signal?.aborted) throw error;
      const reason = error?.name === "Error" && error.message ? error.message : "请检查本地服务或刷新工作区文件列表后重试。";
      throw new Error(`无法读取工作区文件「${entry.path}」。${reason}`, { cause: error });
    }
  }
  return files;
}
