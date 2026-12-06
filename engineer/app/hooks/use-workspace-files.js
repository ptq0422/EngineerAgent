"use client";

import { useEffect, useState } from "react";
import { workspaceEntries, workspaceRequest } from "../lib/local-workspace";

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
  const [limited, setLimited] = useState(false);
  const [folderBusy, setFolderBusy] = useState(true);
  const [note, setNote] = useState("");
  const [folderChange, setFolderChange] = useState(null);

  useEffect(() => {
    if (!restored) return;
    let current = true;
    workspaceRequest(undefined, bindingId, threadId).then(result => {
      if (!current) return;
      setFolder(result.outputFolder ?? null);
      setDefaultFolder(result.defaultOutputFolder ?? null);
      setFiles(workspaceEntries(result, bindingId, threadId));
      setLimited(result.limited);
      setNote(result.error ?? "");
    }).catch(error => { if (current) setNote(error.message); })
      .finally(() => { if (current) setFolderBusy(false); });
    return () => { current = false; };
  }, [restored, bindingId]);

  async function loadFolder(action) {
    setFolderBusy(true);
    setNote("");
    try {
      if (action === "choose") {
        const selected = await workspaceRequest("choose-workspace", bindingId);
        if (selected.binding) changeBinding(selected.binding);
        return;
      }
      if (action === "reset") {
        if (hasThreadBinding) { changeBinding(undefined); return; }
        return;
      }
      const result = await workspaceRequest(undefined, bindingId, threadId);
      const nextFiles = workspaceEntries(result, bindingId, threadId);
      const folderChanged = (result.outputFolder ?? null) !== folder;
      setFolder(result.outputFolder ?? null);
      setDefaultFolder(result.defaultOutputFolder ?? null);
      setFiles(nextFiles);
      setLimited(result.limited);
      setNote(result.error ?? "");
      setPicked(paths => folderChanged ? [] : paths.filter(path => nextFiles.some(file => file.path === path)));
      setFolderChange(change => ({ nextFiles, folderChanged, seq: (change?.seq ?? 0) + 1 }));
    } catch (error) {
      setNote(error.message);
    } finally {
      setFolderBusy(false);
    }
  }

  return { folder, defaultFolder, files, picked, setPicked, limited, folderBusy, note, setNote, loadFolder, folderChange };
}
