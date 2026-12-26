"use client";

import { useEffect, useState } from "react";
import Icon from "./ui-icon";

export const themeKey = "engineering-chat:theme";

function readTheme() {
  try { return localStorage.getItem(themeKey) === "dark" ? "dark" : "light"; }
  catch { return "light"; }
}

function applyTheme(theme) {
  if (theme === "dark") document.documentElement.dataset.theme = "dark";
  else delete document.documentElement.dataset.theme;
}

export default function ThemeToggle() {
  const [theme, setTheme] = useState("light");

  useEffect(() => {
    const saved = readTheme();
    setTheme(saved);
    applyTheme(saved);
  }, []);

  // 多个标签页同时打开时，切换后彼此同步。
  useEffect(() => {
    function onStorage(event) {
      if (event.key !== themeKey) return;
      const next = event.newValue === "dark" ? "dark" : "light";
      setTheme(next);
      applyTheme(next);
    }
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  function toggle() {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    setTheme(next);
    applyTheme(next);
    try { localStorage.setItem(themeKey, next); } catch {}
  }

  // 图标与文案由 CSS 依据 data-theme 切换，避免首帧 state 未同步导致文案闪一下。
  return <button type="button" className="theme-toggle" onClick={toggle}
    aria-label="切换深浅色主题" title="切换深浅色主题">
    <span className="theme-icon theme-icon-light"><Icon name="moon" /></span>
    <span className="theme-icon theme-icon-dark"><Icon name="sun" /></span>
    <span className="theme-label theme-label-light">深色</span>
    <span className="theme-label theme-label-dark">浅色</span>
  </button>;
}
