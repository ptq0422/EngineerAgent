import Link from "next/link";
import Icon from "./ui-icon";

export const resourcePages = [
  { id: "library", label: "知识库", icon: "books" },
  { id: "templates", label: "模板库", icon: "file" },
  { id: "settings", label: "设置", icon: "sliders", title: "工作台设置 · 图纸单位、成果保存位置和 CAD 资源" },
];

// 资料区内的切换共用一条历史记录，让浏览器后退直接回到入口页。
export function ResourceLink(props) {
  return <Link {...props} replace />;
}

export function WorkbenchBrand({ fromResource = false }) {
  const BrandLink = fromResource ? ResourceLink : "a";
  return <BrandLink className="workbench-brand" href="/">
    <span className="workbench-brand-icon"><Icon name="drawing" /></span>
    <span>工程成果工作台</span>
  </BrandLink>;
}

export function WorkspaceLinks({ page, currentHref }) {
  const EntryLink = page ? ResourceLink : "a";
  return <nav className="workspace-links" aria-label="工程资料导航">
    {resourcePages.map(({ id, label, icon, title }) => <EntryLink key={id} className="icon-label" href={page === id && currentHref ? currentHref : `/${id}`} title={title}
      aria-current={page === id ? "page" : undefined}><Icon name={icon} />{label}</EntryLink>)}
  </nav>;
}
