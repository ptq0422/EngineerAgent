"use client";

// 状态徽标：统一 5 套历史实现的色调、圆角与字号。
const tones = ["neutral", "brand", "success", "danger", "warning", "info", "muted"];

export default function Badge({ tone = "neutral", icon = null, className = "", children, ...rest }) {
  const safeTone = tones.includes(tone) ? tone : "neutral";
  return <span className={`ui-badge ui-badge--${safeTone}${className ? ` ${className}` : ""}`} {...rest}>
    {icon}
    {children}
  </span>;
}
