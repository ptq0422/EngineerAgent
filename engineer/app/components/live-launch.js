import Link from "next/link";
import styles from "../live/live.module.css";

export default function LiveLaunch({ thread, binding, local, snapshot }) {
  const params = new URLSearchParams({ thread, ...(binding && { binding }) });
  const selected = snapshot || local;
  if (selected && (snapshot || /\.(sldprt|sldasm|step|stp)$/i.test(selected.name))) {
    const url = selected.previewUrl || selected.url || "";
    const query = new URLSearchParams(url.split("?")[1]);
    if (url.startsWith("/api/tasks?")) {
      params.set("task", query.get("file"));
      if (query.has("livePart")) params.set("part", query.get("livePart"));
    }
    params.set("source", selected.path || selected.name);
  }
  return <Link href={"/live?" + params} className={styles.launch}
    title={params.has("source") ? "在实时建模中编辑当前零件的副本" : "新建实时建模零件"}
    aria-label="实时建模">
    <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round">
      <path d="m12 2 9 5v10l-9 5-9-5V7zM3 7l9 5 9-5M12 12v10" />
      <path d="m7.5 4.5 9 5v5l-4.5 2.6" stroke="#66f8ff" />
    </svg>
    <b>实时建模</b>
    <svg width="13" height="13" viewBox="0 0 14 14" fill="none" stroke="currentColor" strokeWidth="1.6">
      <path d="M3 11 11 3M4 3h7v7" />
    </svg>
  </Link>;
}
