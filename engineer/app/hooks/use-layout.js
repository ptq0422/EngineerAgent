"use client";

import { useCallback, useEffect, useState } from "react";

// 四栏布局状态：折叠、宽度、画布最大化。宽度做上下限约束，避免拖成不可用。
const storageKey = "engineering-chat:layout";

const limits = {
  nav: { min: 160, max: 340, fallback: 220 },
  files: { min: 180, max: 420, fallback: 240 },
  agent: { min: 300, max: 560, fallback: 360 },
};

const defaults = {
  nav: true, files: true, agent: true, maximized: false,
  navWidth: limits.nav.fallback, filesWidth: limits.files.fallback, agentWidth: limits.agent.fallback,
};

function useMediaQuery(query) {
  const [matches, setMatches] = useState(false);
  useEffect(() => {
    const list = window.matchMedia(query);
    const update = () => setMatches(list.matches);
    update();
    list.addEventListener("change", update);
    return () => list.removeEventListener("change", update);
  }, [query]);
  return matches;
}

export default function useLayout() {
  const [state, setState] = useState(defaults);
  const compact = useMediaQuery("(max-width: 1280px)");
  const tiny = useMediaQuery("(max-width: 1024px)");

  useEffect(() => {
    try {
      const stored = JSON.parse(localStorage.getItem(storageKey) ?? "null");
      if (stored && typeof stored === "object") setState(current => ({ ...current, ...stored }));
    } catch {}
  }, []);

  // 拖拽时会高频更新，延迟写入避免每次都落盘。
  useEffect(() => {
    const timer = setTimeout(() => {
      try { localStorage.setItem(storageKey, JSON.stringify(state)); } catch {}
    }, 250);
    return () => clearTimeout(timer);
  }, [state]);

  const toggle = useCallback(key => setState(current => {
    if (current.maximized) return { ...current, maximized: false, [key]: !current[key] };
    return { ...current, [key]: !current[key] };
  }), []);

  const toggleMaximized = useCallback(() => setState(current => ({ ...current, maximized: !current.maximized })), []);

  const resize = useCallback((key, width) => setState(current => {
    const limit = limits[key];
    if (!limit) return current;
    const next = Math.min(limit.max, Math.max(limit.min, Math.round(width)));
    return { ...current, [`${key}Width`]: next };
  }), []);

  // 窄屏改为单列堆叠，面板按用户开关显示；中等宽度自动收起文件栏，保证画布可读。
  // 最大化时只留画布，其余面板让位。
  const stacked = tiny;
  const maximized = state.maximized;
  const visible = {
    nav: state.nav && !maximized,
    files: state.files && (stacked || !compact) && !maximized,
    agent: state.agent && !maximized,
  };

  const columns = maximized
    ? "minmax(0, 1fr)"
    : [
      visible.nav ? `${state.navWidth}px` : null,
      visible.files ? `${state.filesWidth}px` : null,
      "minmax(0, 1fr)",
      visible.agent ? `${state.agentWidth}px` : null,
    ].filter(Boolean).join(" ");

  return {
    ...state, ...visible, columns, compact, tiny, stacked, limits,
    toggle, toggleMaximized, resize,
  };
}
