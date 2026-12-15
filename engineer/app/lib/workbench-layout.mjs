export const layoutStorageKey = "engineering-chat:layout";

export const panelLimits = {
  nav: { min: 160, max: 340, fallback: 232 },
  files: { min: 180, max: 420, fallback: 244 },
  agent: { min: 300, max: 680, fallback: 420 },
};

// These functions also run in the document head. Keep them self-contained for first paint.
function readLayout(key, limits) {
  let saved;
  try { saved = JSON.parse(localStorage.getItem(key) || "null"); } catch {}
  const oldDefaults = saved?.navWidth === 220 && saved?.filesWidth === 240 && saved?.agentWidth === 360;
  const state = { maximized: saved?.maximized === true };
  for (const [panel, { min, max, fallback }] of Object.entries(limits)) {
    const width = saved?.[panel + "Width"];
    const formerAgentDefault = panel === "agent" && width === 328;
    state[panel] = typeof saved?.[panel] === "boolean" ? saved[panel] : panel !== "files";
    state[panel + "Width"] = !oldDefaults && !formerAgentDefault && Number.isFinite(width) ? Math.min(max, Math.max(min, width)) : fallback;
  }
  return state;
}

export function applyWorkbenchLayout(state) {
  const root = document.documentElement;
  for (const panel of ["nav", "files", "agent"]) {
    root.style.setProperty("--workbench-" + panel + "-width", state[panel + "Width"] + "px");
    root.toggleAttribute("data-workbench-hide-" + panel, !state[panel] || state.maximized);
  }
}

export const readWorkbenchLayout = () => readLayout(layoutStorageKey, panelLimits);
export const layoutBootstrap = `(${applyWorkbenchLayout})((${readLayout})(${JSON.stringify(layoutStorageKey)}, ${JSON.stringify(panelLimits)}));`;
export const defaultLayout = {
  nav: true, files: false, agent: true, maximized: false,
  navWidth: panelLimits.nav.fallback, filesWidth: panelLimits.files.fallback, agentWidth: panelLimits.agent.fallback,
};
