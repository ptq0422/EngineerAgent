"use client";

import { useRef, type ReactNode } from "react";
import ThemeToggle from "./theme-toggle";
import { resourcePages, WorkbenchBrand, WorkspaceLinks } from "./workbench-navigation";
import ResourceTutorial from "./resource-tutorial";

export default function ResourcePage({ page, currentHref, headingAside, tutorial = false, children }: {
  page: "library" | "templates" | "settings"; currentHref?: string; headingAside?: ReactNode; tutorial?: boolean; children: ReactNode;
}) {
  const rootRef = useRef<HTMLDivElement>(null);
  return <div className="resource-page" ref={rootRef}>
    <header className="resource-top">
      <div className="resource-top-inner">
        <WorkbenchBrand fromResource />
        <WorkspaceLinks page={page} currentHref={currentHref} />
        <ThemeToggle />
      </div>
    </header>
    <main className="resource-content">
      <div className="resource-heading">
        <h1>{resourcePages.find(item => item.id === page)?.label}</h1>
        {tutorial ? <div className="resource-heading-actions">{headingAside}
          <ResourceTutorial key={page} page={page} rootRef={rootRef} />
        </div> : headingAside}
      </div>
      {children}
    </main>
  </div>;
}
