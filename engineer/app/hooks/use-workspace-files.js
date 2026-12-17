"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { workspaceEntry, workspaceRequest } from "../lib/local-workspace";

/**
 * 工作区文件列表：folder / files / picked / limited / note 与刷新动作。
 * 目录变化时只发布 folderChange 信号（带自增 seq），由调用方决定清空哪些关联状态，
 * 避免这里反向依赖预览与引用逻辑造成循环。
 */
export default function useWorkspaceFiles({ restored, bindingId, threadId, hasThreadBinding, changeBinding }) {
  const [folder, setFolder] = useState(null);
  const [defaultFolder, setDefaultFolder] = useState(null);
  const [files, setFiles] = useState([]);
  const [picked, setPicked] = useState([]);
  const [directory, setDirectory] = useState("");
  const [workspaceId, setWorkspaceId] = useState(null);
  const [folderBusy, setFolderBusy] = useState(true);
  const [note, setNote] = useState("");
  const [folderChange, setFolderChange] = useState(null);
  const requestId = useRef(0);
  const currentDirectory = useRef("");

  useEffect(() => {
    if (!restored) return;
    void loadFolder("navigate", "");
    return () => { requestId.current += 1; };
  }, [restored, bindingId, threadId]);

  async function loadFolder(action, path = currentDirectory.current) {
    const id = ++requestId.current;
    setFolderBusy(true);
    setNote("");
    try {
      if (action === "choose") {
        const selected = await workspaceRequest({ action: "choose-workspace", binding: bindingId });
        if (id === requestId.current && selected.binding) changeBinding(selected.binding);
        return;
      }
      if (action === "reset") {
        if (hasThreadBinding) { changeBinding(undefined); return; }
        return;
      }
      const result = await workspaceRequest({ binding: bindingId, thread: threadId, directory: path });
      if (id !== requestId.current) return;
      const folderChanged = (result.outputFolder ?? null) !== folder;
      setFolder(result.outputFolder ?? null);
      setDefaultFolder(result.defaultOutputFolder ?? null);
      currentDirectory.current = path;
      setDirectory(path);
      setWorkspaceId(result.workspaceId ?? null);
      setFiles(result.files);
      setNote(result.error ?? "");
      if (folderChanged) {
        setPicked([]);
        setFolderChange(change => ({ folderChanged: true, seq: (change?.seq ?? 0) + 1 }));
      } else if (!result.error) {
        setPicked(paths => paths.filter(item => item.split("/").slice(0, -1).join("/") !== path ||
          result.files.some(file => file.path === item && file.kind === "file")));
      }
    } catch (error) {
      if (id === requestId.current) setNote(error.message);
    } finally {
      if (id === requestId.current) setFolderBusy(false);
    }
  }

  const resolveFile = useCallback(path => workspaceId && path && !path.startsWith("上传/") && !/^(?:[a-z]+:|[/\\])/i.test(path)
    ? workspaceEntry(path, workspaceId, bindingId, threadId) : null, [workspaceId, bindingId, threadId]);

  async function archiveAttachment(file) {
    if (!workspaceId) throw new Error("当前工作区不可用，请先选择或刷新文件夹。");
    const form = new FormData();
    form.set("file", file);
    form.set("workspaceId", workspaceId);
    form.set("thread", threadId);
    if (bindingId) form.set("binding", bindingId);
    const response = await fetch("/api/workspace-attachments", { method: "POST", body: form });
    const result = await response.json().catch(() => null);
    if (!response.ok || !result?.path) throw new Error(result?.error || `无法保存「${file.name}」到工作区。`);
    return result;
  }

  return { folder, defaultFolder, files, directory, resolveFile, picked, setPicked, folderBusy, note, setNote,
    loadFolder, folderChange, archiveAttachment };
}
