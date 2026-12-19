"use client";

import { useSearchParams } from "next/navigation";
import { Suspense, useRef, type ReactNode } from "react";
import ThemeToggle from "./theme-toggle";
import { resourcePages, ResourceLink, WorkbenchBrand } from "./workbench-navigation";
import Icon from "./ui-icon";
import ResourceTutorial from "./resource-tutorial";

function ResourceNav({ page }: { page: string }) {
  const thread = useSearchParams().get("thread");
  const suffix = thread === null ? "" : "?" + new URLSearchParams({ thread });
  return <nav className="resource-nav" aria-label="工程资料导航">
    {resourcePages.map(({ id, label, icon }) => id === page
      ? <span key={id} aria-current="page"><Icon name={icon} />{label}</span>
      : <ResourceLink key={id} href={`/${id}${suffix}`}><Icon name={icon} />{label}</ResourceLink>)}
  </nav>;
}

export default function ResourcePage({ page, headingAside, tutorial = false, children }: {
  page: "library" | "templates" | "settings"; headingAside?: ReactNode; tutorial?: boolean; children: ReactNode;
}) {
  const rootRef = useRef<HTMLDivElement>(null);
  return <div className="resource-page" ref={rootRef}>
    <header className="resource-top">
      <div className="resource-top-inner">
        <WorkbenchBrand fromResource />
        <Suspense><ResourceNav page={page} /></Suspense>
        <ResourceLink href="/" className="resource-back icon-label"><Icon name="back" />返回工作台</ResourceLink>
        <ThemeToggle />
      </div>
    </header>
    <main className="resource-content">
      <div className="resource-heading">
        <div className="resource-intro">
          <h1>{resourcePages.find(item => item.id === page)?.label}</h1>
          {page === "library" && <p>输入关键词筛选文件名，按回车检索规范正文。</p>}
          {page === "templates" && <p>为同一段对话分别选用图纸和文档模板。</p>}
        </div>
        {tutorial ? <div className="resource-heading-actions">{headingAside}
          <ResourceTutorial key={page} page={page} rootRef={rootRef} />
        </div> : headingAside}
      </div>
      {children}
    </main>
  </div>;
}
