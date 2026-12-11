"use client";

import { useEffect, useMemo, useRef } from "react";
import useTutorialPlacement from "../hooks/use-tutorial-placement";
import TutorialCard from "./tutorial-card";

function selectorsFor(targets = []) {
  return targets.map(name => `[data-tutorial-target="${name}"]`);
}

export default function TutorialWalkthrough({ rootRef, label, lesson, step = 0, onStep, onClose, onComplete = onClose, onChapters, nextChapter,
  autoScroll = false, children }) {
  const cardRef = useRef(null);
  const current = lesson[step];
  const targets = useMemo(() => selectorsFor(current.targets), [current.targets]);
  const dialogTargets = useMemo(() => selectorsFor(current.dialogTargets), [current.dialogTargets]);
  const placement = useTutorialPlacement(rootRef, cardRef, targets, dialogTargets);
  const canScrollPage = autoScroll && !placement?.slot;
  const lastStep = Boolean(onStep) && step === lesson.length - 1;

  useEffect(() => {
    if (!canScrollPage || rootRef.current?.querySelector("dialog:modal")) return;
    for (const selector of targets) {
      const element = [...(rootRef.current?.querySelectorAll(selector) ?? [])].find(node => node.getClientRects().length);
      if (!element) continue;
      const { top, bottom } = element.getBoundingClientRect();
      if (top < 16 || bottom > window.innerHeight - 16) element.scrollIntoView({ block: "center" });
      break;
    }
  }, [canScrollPage, rootRef, targets]);

  return <TutorialCard placement={placement} cardRef={cardRef} label={label} title={current.title}
    description={placement?.compact && current.compactDescription ? current.compactDescription : current.description}
    progress={onStep ? { current: step + 1, total: lesson.length } : undefined}
    actions={!placement?.slot && !placement?.compact ? current.actions : undefined}
    onClose={onClose} onChapters={!placement?.slot ? onChapters : undefined}
    onPrevious={onStep && step > 0 ? () => onStep(step - 1) : undefined}
    onNext={onStep && step < lesson.length - 1 ? () => onStep(step + 1) : undefined}
    onComplete={lastStep ? onComplete : undefined} nextChapter={lastStep ? nextChapter : undefined}>
    {children}
  </TutorialCard>;
}
