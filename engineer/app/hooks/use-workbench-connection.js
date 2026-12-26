"use client";

import { useEffect, useRef, useState } from "react";
import { defaultSelection, modelChoices, reasoningOptions } from "../lib/model-choices";

const selectionKey = "engineering-chat:last-connection";
const reasoningKey = "engineering-chat:reasoning-effort";

export default function useWorkbenchConnection(initialSettings, loadPresets) {
  const [settings, setSettings] = useState(() => ({ ...initialSettings, presetsLoading: loadPresets }));
  const [selection, setSelection] = useState(() => loadPresets ? "" : defaultSelection(initialSettings));
  const [preferredReasoning, setPreferredReasoning] = useState("");
  const userSelected = useRef(false);

  useEffect(() => {
    try { setPreferredReasoning(localStorage.getItem(reasoningKey) || ""); } catch {}
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let saved = "";
    try { saved = localStorage.getItem(selectionKey) || ""; } catch {}
    function restore(next, persist) {
      if (userSelected.current) return;
      const value = modelChoices(next).some(item => item.value === saved) ? saved : defaultSelection(next);
      setSelection(value);
      if (persist && value) {
        try { localStorage.setItem(selectionKey, value); } catch {}
      }
    }
    if (!loadPresets || modelChoices(initialSettings).some(item => item.value === saved)) {
      restore(initialSettings, !loadPresets);
    }
    if (loadPresets) {
      fetch("/api/connections", { cache: "no-store", signal: controller.signal })
        .then(response => response.ok ? response.json() : {})
        .catch(() => ({}))
        .then(({ presets, preferredPreset, reasoningEfforts }) => {
          if (controller.signal.aborted) return;
          const models = { presets, preferredPreset, reasoningEfforts, presetsLoading: false };
          setSettings(current => ({ ...current, ...models }));
          restore({ ...initialSettings, ...models }, true);
        });
    }
    return () => controller.abort();
  }, [initialSettings, loadPresets]);

  function selectConnection(value) {
    userSelected.current = true;
    setSelection(value);
    try { localStorage.setItem(selectionKey, value); } catch {}
  }

  function selectReasoning(effort) {
    setPreferredReasoning(effort);
    try { localStorage.setItem(reasoningKey, effort); } catch {}
  }

  function connectionSaved(next, mode, reset, profileId) {
    const updated = { ...next, presets: settings.presets, preferredPreset: settings.preferredPreset,
      reasoningEfforts: settings.reasoningEfforts, presetsLoading: settings.presetsLoading };
    setSettings(updated);
    if (mode === "analysis") return;
    const target = `model:${profileId}`;
    if (!reset) selectConnection(target);
    else if (selection === target) selectConnection(defaultSelection(updated));
  }

  const reasoningEffort = reasoningOptions(settings, selection).includes(preferredReasoning) ? preferredReasoning : "";
  return { settings, selection, selectConnection, connectionSaved, reasoningEffort, selectReasoning };
}
