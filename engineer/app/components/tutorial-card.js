"use client";

import { createPortal } from "react-dom";
import Button from "./ui/button";
import IconButton from "./ui/icon-button";

export function closeTutorialDialog(slot) {
  const dialog = slot?.closest("dialog");
  if (!dialog) return true;
  if (typeof dialog.requestClose === "function") dialog.requestClose();
  else if (dialog.dispatchEvent(new Event("cancel", { cancelable: true }))) dialog.close();
  return !dialog.open;
}

export default function TutorialCard({ placement, cardRef, label, title, description, progress, children,
  actions, onClose, onChapters, onPrevious, onNext, onComplete, nextChapter }) {
  if (!placement || placement.paused) return null;
  const { box, slot, docked, compact, side, width, x, y, maxHeight } = placement;
  const card = <aside className="workbench-tutorial" ref={cardRef} data-docked={docked ? "" : undefined}
    data-compact={compact ? "" : undefined} style={docked ? undefined : { maxHeight }} aria-label="使用教程">
    <div className="workbench-tutorial-header">
      <span>{label}</span>
      <div className="workbench-tutorial-header-actions">
        {onChapters && <Button size="sm" variant="ghost" onClick={onChapters}>教程目录</Button>}
        <IconButton size="sm" icon="close" label="关闭教程" onClick={onClose} />
      </div>
    </div>
    <div className="workbench-tutorial-body" aria-live="polite">
      <div className="workbench-tutorial-heading">
        <h2>{title}</h2>
        {progress && <span aria-label={`第 ${progress.current} 步，共 ${progress.total} 步`}>
          {progress.current} / {progress.total}
        </span>}
      </div>
      {description && <p>{description}</p>}
      {children}
      {nextChapter && <p className="workbench-tutorial-next-chapter">接下来可以学习「{nextChapter.label}」。</p>}
    </div>
    {actions && <div className="workbench-tutorial-actions">{actions}</div>}
    <div className="workbench-tutorial-footer">
      <Button size="sm" variant="ghost" className="workbench-tutorial-skip" onClick={onClose}>跳过教程</Button>
      {onPrevious && <Button size="sm" variant="ghost" onClick={onPrevious}>上一步</Button>}
      {onNext && <Button size="sm" variant="primary" onClick={onNext}>下一步</Button>}
      {onComplete && <Button size="sm" variant={nextChapter ? "secondary" : "primary"} onClick={onComplete}>完成教程</Button>}
      {nextChapter && <Button size="sm" variant="primary" onClick={() => {
        if (closeTutorialDialog(slot)) nextChapter.onOpen();
      }}>下一章</Button>}
    </div>
  </aside>;
  if (docked) return createPortal(card, slot);
  const offset = box && (side === "left" || side === "right" ? (box.top + box.bottom) / 2 - y : (box.left + box.right) / 2 - x);
  return createPortal(<>
    {box && !slot && <div className="workbench-tutorial-highlight" aria-hidden="true"
      style={{ left: box.left - 3, top: box.top - 3, width: box.right - box.left + 6, height: box.bottom - box.top + 6 }} />}
    <div className="workbench-tutorial-float" data-side={side}
      style={{ left: x, top: y, width, "--tutorial-pointer": `${(offset ?? 0) - 4}px` }}>
      {card}
    </div>
  </>, slot ?? document.body);
}
