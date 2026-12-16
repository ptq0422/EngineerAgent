"use client";

import { useCallback, useLayoutEffect, useRef, useState, useSyncExternalStore } from "react";
import { applyWorkbenchLayout, defaultLayout, layoutStorageKey, panelLimits, readWorkbenchLayout } from "../lib/workbench-layout.mjs";

const serverMediaSnapshot = () => false;

function useMediaQuery(query) {
  const subscribe = useCallback(notify => {
    const media = window.matchMedia(query);
    media.addEventListener("change", notify);
    return () => media.removeEventListener("change", notify);
  }, [query]);
  const snapshot = useCallback(() => window.matchMedia(query).matches, [query]);
  return useSyncExternalStore(subscribe, snapshot, serverMediaSnapshot);
}

export default function useLayout() {
  const [state, setState] = useState(defaultLayout);
  const layout = useRef(defaultLayout);
  const compact = useMediaQuery("(max-width: 1280px)");
  const navDrawer = useMediaQuery("(max-width: 1024px)");
  const mobile = useMediaQuery("(max-width: 820px)");

  useLayoutEffect(() => {
    const restored = readWorkbenchLayout();
    layout.current = restored;
    applyWorkbenchLayout(restored);
    setState(restored);
  }, []);

  const update = useCallback(change => {
    const next = change(layout.current);
    layout.current = next;
    applyWorkbenchLayout(next);
    setState(next);
    try { localStorage.setItem(layoutStorageKey, JSON.stringify(next)); } catch {}
  }, []);

  const toggle = useCallback(key => update(current => ({
    ...current, maximized: false, [key]: current.maximized || !current[key],
  })), [update]);
  const toggleMaximized = useCallback(() => update(current => ({ ...current, maximized: !current.maximized })), [update]);
  const showAgent = useCallback(() => {
    if (!layout.current.agent || layout.current.maximized) update(current => ({ ...current, agent: true, maximized: false }));
  }, [update]);
  const resize = useCallback((key, width) => update(current => ({ ...current, [key + "Width"]: width })), [update]);

  return {
    ...state, nav: state.nav && !navDrawer && !state.maximized,
    files: state.files && !compact && !state.maximized,
    agent: mobile || (state.agent && !state.maximized),
    compact, navDrawer, mobile, toggle, toggleMaximized, showAgent, resize,
  };
}
