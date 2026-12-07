"use client";

import Icon from "../ui-icon";

// 纯图标按钮。label 必填，作为无障碍名称与默认 tooltip。
export default function IconButton({ icon, label, size = "md", className = "", type = "button", title, children, ...rest }) {
  return <button type={type} aria-label={label} title={title ?? label}
    className={["ui-icon-button", size === "sm" && "ui-icon-button--sm", className].filter(Boolean).join(" ")} {...rest}>
    {typeof icon === "string" ? <Icon name={icon} /> : icon}
    {children}
  </button>;
}
