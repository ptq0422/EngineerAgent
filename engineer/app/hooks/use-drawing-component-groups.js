"use client";

import { useEffect, useMemo, useState } from "react";
import { drawingComponentGroups } from "../lib/drawing-components.mjs";

export default function useDrawingComponentGroups(entities, resources, { open, sourceKey, binding }) {
  const [lookup, setLookup] = useState(null);
  const nativeGroups = useMemo(() => drawingComponentGroups(entities, resources), [entities, resources]);
  const ids = nativeGroups.flatMap(group => group.unresolvedId || []).sort().join(",");
  useEffect(() => {
    if (!open || !ids) return;
    const controller = new AbortController();
    const { signal } = controller;
    async function resolveNames() {
      for (const id of ids.split(",")) {
        const query = new URLSearchParams({ action: "components", query: id });
        if (binding) query.set("binding", binding);
        const response = await fetch(`/api/engineering?${query}`, { cache: "no-store", signal });
        if (!response.ok || signal.aborted) return;
        const data = await response.json();
        const match = data.components?.find(row => row.component_id === id);
        if (signal.aborted) return;
        if (match) setLookup(previous => ({ sourceKey, binding, resources: {
          ...(previous && previous.sourceKey === sourceKey && previous.binding === binding ? previous.resources : {}), [id]: match,
        } }));
      }
    }
    resolveNames().catch(() => { /* The native DWG names remain available when the catalog is offline. */ });
    return () => controller.abort();
  }, [open, ids, sourceKey, binding]);

  return useMemo(() => lookup && lookup.sourceKey === sourceKey && lookup.binding === binding
    ? drawingComponentGroups(entities, [...Object.values(lookup.resources), ...(resources ?? [])])
    : nativeGroups, [lookup, sourceKey, binding, entities, resources, nativeGroups]);
}
