"use client";

import { useCallback, useEffect, useState } from "react";

// 四栏布局状态：折叠、宽度、画布最大化。宽度做上下限约束，避免拖成不可用。
const storageKey = "engineering-chat:layout";

const limits = {
  nav: { min: 160, max: 340, fallback: 180 },
  files: { min: 180, max: 420, fallback: 216 },
  agent: { min: 300, max: 560, fallback: 328 },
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
  const mobile = useMediaQuery("(max-width: 1024px)");

  useEffect(() => {
    try {
      const stored = JSON.parse(localStorage.getItem(storageKey) ?? "null");
      if (stored && typeof stored === "object") {
        const oldDefaults = stored.navWidth === 220 && stored.filesWidth === 240 && stored.agentWidth === 360;
        if (oldDefaults) {
          delete stored.navWidth;
          delete stored.filesWidth;
          delete stored.agentWidth;
        }
        setState(current => ({ ...current, ...stored }));
      }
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
  const showAgent = useCallback(() => setState(current => current.agent && !current.maximized
    ? current : { ...current, agent: true, maximized: false }), []);

  const resize = useCallback((key, width) => setState(current => {
    const limit = limits[key];
    if (!limit) return current;
    const next = Math.min(limit.max, Math.max(limit.min, Math.round(width)));
    return { ...current, [`${key}Width`]: next };
  }), []);

  // 中等宽度把文件移入抽屉，窄屏通过独立视图切换图纸和对话。
  const maximized = state.maximized;
  const visible = {
    nav: state.nav && !mobile && !maximized,
    files: state.files && !compact && !maximized,
    agent: mobile || (state.agent && !maximized),
  };

  const panelTrack = key => visible[key] ? `minmax(${limits[key].min}px, ${state[`${key}Width`]}px)` : null;
  const columns = [
    panelTrack("nav"),
    panelTrack("files"),
    "minmax(360px, 1fr)",
    panelTrack("agent"),
  ].filter(Boolean).join(" ");

  return {
    ...state, ...visible, columns, compact, mobile, limits,
    toggle, toggleMaximized, showAgent, resize,
  };
}
