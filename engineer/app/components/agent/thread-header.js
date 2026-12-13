"use client";

import Button from "../ui/button";
import Badge from "../ui/badge";
import IconButton from "../ui/icon-button";

// 对话头部：标题、当前项目、运行状态与操作入口。
export default function ThreadHeader({ project, running, pending = 0, disabled, onOpenSettings, onTutorial }) {
  return <header className="thread-header">
    <div className="thread-header-title">
      <h2>对话</h2>
      {project && <p className="thread-header-project" title={project.name}>{project.name}</p>}
    </div>
    <div className="thread-header-actions">
      {running
        ? <Badge tone="brand" role="status"><span className="progress-spinner" aria-hidden="true" />生成中</Badge>
        : pending > 0 ? <Badge tone="warning">{pending} 个任务待处理</Badge> : null}
      {onTutorial && <IconButton size="sm" icon="books" label="工作台教程" data-tutorial-target="workspace-tutorial"
        onClick={onTutorial} />}
      <Button variant="ghost" size="sm" icon="sliders" disabled={running || disabled}
        onClick={onOpenSettings} aria-label="对话设置" title="对话设置">设置</Button>
    </div>
  </header>;
}
