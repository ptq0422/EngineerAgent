import Link from "next/link";
import Icon from "./ui-icon";

export const resourcePages = [
  { id: "library", label: "资料库", icon: "books" },
  { id: "templates", label: "模板库", icon: "layout" },
  { id: "settings", label: "设置", icon: "settings", title: "工作台设置 · 图纸单位、成果保存位置和 CAD 资源" },
];

// 资料区内的切换共用一条历史记录，让浏览器后退直接回到入口页。
export function ResourceLink(props) {
  return <Link {...props} replace />;
}

export function WorkbenchBrand({ fromResource = false }) {
  const BrandLink = fromResource ? ResourceLink : Link;
  return <BrandLink className="workbench-brand" href="/" aria-label="EngineerAgent 工程成果工作台" title="返回工程成果工作台">
    <svg className="workbench-brand-icon" aria-hidden="true" viewBox="0 0 32 32" fill="currentColor">
      <path d="M16 1 30 8.5 16 16 2 8.5Z" />
      <path d="M2 12 16 19.5 30 12v5.5L16 25 2 17.5Z" />
      <path d="M2 21 16 28.5 30 21v3L16 31.5 2 24Z" />
    </svg>
    <span>EngineerAgent</span>
  </BrandLink>;
}

export function WorkspaceLinks() {
  return <nav className="workspace-links" aria-label="工程资料导航">
    {resourcePages.map(({ id, label, icon, title }) => <Link key={id} className="icon-label" href={`/${id}`} title={title}>
      <Icon name={icon} />{label}
    </Link>)}
  </nav>;
}
