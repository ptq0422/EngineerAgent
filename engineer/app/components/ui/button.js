"use client";

import Icon from "../ui-icon";

// 文字按钮：四种变体覆盖主要操作、次要操作、无边框文字与危险操作。
const variants = ["primary", "secondary", "ghost", "danger"];
const sizes = ["sm", "md"];

function classes(variant, size, className) {
  return [
    "ui-button",
    `ui-button--${variants.includes(variant) ? variant : "secondary"}`,
    size !== "md" && sizes.includes(size) ? `ui-button--${size}` : null,
    className,
  ].filter(Boolean).join(" ");
}

export default function Button({ variant = "secondary", size = "md", icon = null, className = "", type = "button", children, ...rest }) {
  const glyph = typeof icon === "string" ? <Icon name={icon} /> : icon;
  return <button type={type} className={classes(variant, size, className)} {...rest}>
    {glyph}
    {children}
  </button>;
}
