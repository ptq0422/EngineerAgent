"use client";

import { useState } from "react";

export default function OpenOutput({ receipt }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  if (!receipt) return null;
  return <>
    <button type="button" disabled={busy} onClick={async () => {
      setBusy(true);
      setError("");
      try {
        const response = await fetch("/api/engineering", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action: "open-output", receipt }),
        });
        if (!response.ok) throw new Error((await response.json()).error);
      } catch (error) {
        setError(error.message || "无法打开保存位置。");
      } finally {
        setBusy(false);
      }
    }}>打开保存位置</button>
    {error && <p role="alert">{error}</p>}
  </>;
}
