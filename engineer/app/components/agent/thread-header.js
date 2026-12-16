"use client";

import IconButton from "../ui/icon-button";

export default function ThreadHeader({ children, running, disabled, onOpenSettings, onTutorial }) {
  return <header className="thread-header">
    {children}
    <div className="thread-header-actions">
      {running && <span className="progress-spinner" role="status" aria-label="生成中" title="生成中" />}
      {onTutorial && <IconButton icon="help" label="工作台教程" data-tutorial-target="workspace-tutorial" onClick={onTutorial} />}
      <IconButton icon="sliders" label="对话设置" disabled={running || disabled} onClick={onOpenSettings} />
    </div>
  </header>;
}
