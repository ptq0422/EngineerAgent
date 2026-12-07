import type { ReactNode } from "react";
import ThemeToggle from "./theme-toggle";
import { resourcePages, WorkbenchBrand, WorkspaceLinks } from "./workbench-navigation";

export default function ResourcePage({ page, currentHref, headingAside, children }: {
  page: "library" | "templates" | "settings"; currentHref?: string; headingAside?: ReactNode; children: ReactNode;
}) {
  return <div className="resource-page">
    <header className="resource-top">
      <div className="resource-top-inner">
        <WorkbenchBrand fromResource />
        <WorkspaceLinks page={page} currentHref={currentHref} />
        <ThemeToggle />
      </div>
    </header>
    <main className="resource-content">
      <div className="resource-heading"><h1>{resourcePages.find(item => item.id === page)?.label}</h1>{headingAside}</div>
      {children}
    </main>
  </div>;
}
