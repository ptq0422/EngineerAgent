"use client";

import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import Button from "../components/ui/button";
import Icon from "../components/ui-icon";
import ResourcePage from "../components/resource-page";
import { ResourceLink } from "../components/workbench-navigation";
import { conversationScope, conversationsKey } from "../lib/local-workspace";
import CadTemplates from "./cad-templates";
import WpsTemplates from "./wps-templates";

export type TemplateThread = {
  id: string; title: string; cadTemplate: string; wpsTemplate: string; modelProfile: string;
  binding?: { id?: string; path?: string }; projectDescription?: string; projectBinding?: { id?: string };
};
type TemplateField = "cadTemplate" | "wpsTemplate";
type Category = "cad" | "wps";

function readThread(requestedThreadId: string | null): TemplateThread | null {
  const saved = JSON.parse(localStorage.getItem(conversationsKey) ?? "null");
  const { thread, project, binding } = conversationScope(saved, requestedThreadId ?? undefined);
  return thread ? {
    id: thread.id, title: thread.title || thread.name, cadTemplate: thread.cadTemplate || "", wpsTemplate: thread.wpsTemplate || "",
    modelProfile: localStorage.getItem("engineering-chat:last-connection") || "agent", binding, projectBinding: project?.binding, projectDescription: project?.description,
  } : null;
}

export default function Page() {
  return <Suspense fallback={<ResourcePage page="templates">正在读取…</ResourcePage>}>
    <TemplateRoute />
  </Suspense>;
}

function TemplateRoute() {
  const requestedThreadId = useSearchParams().get("thread");
  return <TemplateLibrary key={requestedThreadId === null ? "current" : `thread:${requestedThreadId}`} requestedThreadId={requestedThreadId} />;
}

function TemplateLibrary({ requestedThreadId }: { requestedThreadId: string | null }) {
  const [category, setCategory] = useState<Category>("cad");
  const [thread, setThread] = useState<TemplateThread | null>(null);
  const [ready, setReady] = useState(false);
  const [storageError, setStorageError] = useState("");

  useEffect(() => {
    function sync() {
      try {
        const savedThread = readThread(requestedThreadId);
        setThread(savedThread);
        setStorageError(requestedThreadId !== null && !savedThread ? "找不到指定的对话。请返回工作台重新打开对话设置。" : "");
      }
      catch { setThread(null); setStorageError("无法读取本地对话。请返回工作台重新打开对话。"); }
      setReady(true);
    }
    function syncCategory() { setCategory(location.hash === "#wps" ? "wps" : "cad"); }
    function onStorage(event: StorageEvent) {
      if (event.key === conversationsKey || event.key === null) sync();
    }
    sync();
    syncCategory();
    window.addEventListener("storage", onStorage);
    window.addEventListener("pageshow", sync);
    window.addEventListener("hashchange", syncCategory);
    return () => {
      window.removeEventListener("storage", onStorage);
      window.removeEventListener("pageshow", sync);
      window.removeEventListener("hashchange", syncCategory);
    };
  }, [requestedThreadId]);

  function bindTemplate(field: TemplateField, id: string) {
    const state = JSON.parse(localStorage.getItem(conversationsKey) ?? "null");
    const target = conversationScope(state, requestedThreadId ?? undefined).thread;
    if (!thread || target?.id !== thread.id) throw new Error(requestedThreadId !== null
      ? "指定的对话已不存在。请返回工作台重新打开对话设置。" : "当前对话已切换，请在新对话中重新选择。");
    state.list = state.list.map((item: { id: string }) => item.id === thread.id ? { ...item, [field]: id } : item);
    localStorage.setItem(conversationsKey, JSON.stringify(state));
    setThread({ ...thread, [field]: id });
  }

  function showCategory(next: Category) {
    setCategory(next);
    history.replaceState(history.state, "", next === "wps" ? "#wps" : location.pathname + location.search);
  }

  const currentHref = requestedThreadId === null ? undefined : `/templates?${new URLSearchParams({ thread: requestedThreadId })}`;
  return <ResourcePage page="templates" tutorial currentHref={currentHref} headingAside={<div className="template-thread" title={thread?.title} data-tutorial-target="template-thread">
      <Icon name="chat" />
      <span>{requestedThreadId === null ? "当前对话" : "目标对话"}</span>
      {thread ? <strong>{thread.title}</strong> : ready ? <ResourceLink href="/">打开工作台</ResourceLink> : <span>读取中…</span>}
    </div>}>
      {storageError && <p className="resource-feedback error" role="alert">{storageError}</p>}
      <nav className="template-tabs" aria-label="模板分类" data-tutorial-target="template-types">
        <Button variant="ghost" icon="drawing" aria-pressed={category === "cad"} onClick={() => showCategory("cad")}>AutoCAD 图纸</Button>
        <Button variant="ghost" icon="file" aria-pressed={category === "wps"} data-tutorial-target="template-wps-tab"
          onClick={() => showCategory("wps")}>WPS 文档</Button>
      </nav>
      <div hidden={category !== "cad"}><CadTemplates thread={thread} bind={name => bindTemplate("cadTemplate", name)} /></div>
      <div hidden={category !== "wps"}><WpsTemplates key={thread?.id || "unbound"} thread={thread}
        bind={id => bindTemplate("wpsTemplate", id)} /></div>
  </ResourcePage>;
}
