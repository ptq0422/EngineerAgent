"use client";

import Icon from "../ui-icon";

// 空态：图标 + 标题 + 说明，可按需附一个操作。
export default function EmptyState({ icon = "folder", title, description, action, className = "", children }) {
  return <div className={`ui-empty${className ? ` ${className}` : ""}`}>
    {icon && <span className="ui-empty-icon" aria-hidden="true">
      {typeof icon === "string" ? <Icon name={icon} /> : icon}
    </span>}
    {title && <strong>{title}</strong>}
    {description && <p>{description}</p>}
    {action}
    {children}
  </div>;
}
