"use client";

import { useEffect, useState } from "react";

/**
 * 图纸文档态：当前激活的视图、生成图纸、来源图纸与本地文件。
 * 只负责「打开的是哪张图」以及来源记忆，不处理文件列表与提示信息，
 * 保证它可以先于其它 hook 初始化。
 */
export default function useCadDocument({ threadId, onOpenArtifact }) {
  const activeDwgKey = `engineering-chat:active-dwg:${threadId}`;
  const [active, setActive] = useState("cad");
  const [generatedCad, setGeneratedCad] = useState(null);
  const [generatedName, setGeneratedName] = useState(null);
  const [activeDwg, setActiveDwg] = useState(null);
  const [local, setLocal] = useState(null);

  function rememberDwg(source) {
    setActiveDwg(source);
    if (source) localStorage.setItem(activeDwgKey, JSON.stringify(source));
    else localStorage.removeItem(activeDwgKey);
  }

  useEffect(() => {
    const opened = event => {
      if (event.detail.threadId !== threadId) return;
      setGeneratedCad(event.detail.cadId);
      setGeneratedName(event.detail.name);
      setLocal(null);
      rememberDwg({ kind: "artifact", id: event.detail.cadId });
      setActive("cad");
      onOpenArtifact?.();
    };
    window.addEventListener("engineering-artifact-open", opened);
    return () => window.removeEventListener("engineering-artifact-open", opened);
  }, [threadId, onOpenArtifact]);

  useEffect(() => {
    const completed = event => {
      const detail = event.detail;
      if (detail.threadId !== threadId) return;
      const current = (activeDwg?.kind === "workspace" ? activeDwg.path : activeDwg?.id) ?? null;
      if (current !== detail.source) return;
      setLocal(null);
      setGeneratedCad(detail.cadId);
      setGeneratedName(detail.name || null);
      rememberDwg({ kind: "artifact", id: detail.cadId });
      setActive("cad");
    };
    window.addEventListener("engineering-artifact-completed", completed);
    return () => window.removeEventListener("engineering-artifact-completed", completed);
  }, [threadId, activeDwg]);

  useEffect(() => {
    try { setActiveDwg(JSON.parse(localStorage.getItem(activeDwgKey) || "null")); }
    catch { setActiveDwg(null); }
  }, [activeDwgKey]);

  async function importDwg(file) {
    setGeneratedCad(null);
    setGeneratedName(null);
    rememberDwg(null);
    const form = new FormData();
    form.set("file", file);
    const response = await fetch("/api/cad", { method: "POST", body: form });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "DWG 导入失败。");
    setLocal(null);
    setGeneratedCad(data.id);
    setGeneratedName(data.name);
    rememberDwg({ kind: "artifact", id: data.id });
    return data;
  }

  return {
    active, setActive, generatedCad, generatedName, setGeneratedCad, setGeneratedName,
    activeDwg, local, setLocal, rememberDwg, importDwg,
  };
}
