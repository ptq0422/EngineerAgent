"use client";

import { useEffect, useRef, useState } from "react";
import { defaultSelection, modelChoices } from "../lib/model-choices";

const selectionKey = "engineering-chat:last-connection";

export default function useWorkbenchConnection(initialSettings, loadPresets) {
  const [settings, setSettings] = useState(() => ({ ...initialSettings, presetsLoading: loadPresets }));
  const [selection, setSelection] = useState(() => loadPresets ? "" : defaultSelection(initialSettings));
  const userSelected = useRef(false);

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
        .then(({ presets, preferredPreset }) => {
          if (controller.signal.aborted) return;
          const models = { presets, preferredPreset, presetsLoading: false };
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

  function connectionSaved(next, _mode, reset, profileId) {
    const updated = { ...next, presets: settings.presets, preferredPreset: settings.preferredPreset, presetsLoading: settings.presetsLoading };
    setSettings(updated);
    const target = `model:${profileId}`;
    if (!reset) selectConnection(target);
    else if (selection === target) selectConnection(defaultSelection(updated));
  }

  return { settings, selection, selectConnection, connectionSaved };
}
