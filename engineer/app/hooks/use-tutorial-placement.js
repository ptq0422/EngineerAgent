"use client";

import { useEffect, useState } from "react";

const margin = 10;
const gap = 12;

function visibleBox(element, viewport) {
  if (!element?.getClientRects().length || getComputedStyle(element).visibility !== "visible") return null;
  const rect = element.getBoundingClientRect();
  let { left, right, top, bottom } = viewport;
  for (let parent = element.parentElement; parent && parent !== document.body; parent = parent.parentElement) {
    const style = getComputedStyle(parent);
    const box = parent.getBoundingClientRect();
    if (/auto|scroll|hidden|clip/.test(style.overflowX)) {
      left = Math.max(left, box.left);
      right = Math.min(right, box.right);
    }
    if (/auto|scroll|hidden|clip/.test(style.overflowY)) {
      top = Math.max(top, box.top);
      bottom = Math.min(bottom, box.bottom);
    }
  }
  const clipped = {
    left: Math.round(Math.max(left, rect.left)), top: Math.round(Math.max(top, rect.top)),
    right: Math.round(Math.min(right, rect.right)), bottom: Math.round(Math.min(bottom, rect.bottom)),
  };
  return clipped.right - clipped.left >= 8 && clipped.bottom - clipped.top >= 8 ? clipped : null;
}

function findTarget(root, selectors, viewport) {
  for (const selector of selectors) {
    for (const element of root.querySelectorAll(selector)) {
      const box = visibleBox(element, viewport);
      if (box) return { element, box };
    }
  }
  return null;
}

function cardPosition(viewport, anchor, protectedBox, width, height) {
  const left = viewport.left + margin;
  const right = viewport.right - margin;
  const top = viewport.top + margin;
  const bottom = viewport.bottom - margin;
  if (!anchor) return { x: left, y: top, maxHeight: bottom - top };

  const box = protectedBox || anchor;
  const clamp = (value, start, end) => Math.max(start, Math.min(value, end));
  const centeredX = clamp((anchor.left + anchor.right - width) / 2, left, right - width);
  const centeredY = clamp((anchor.top + anchor.bottom - height) / 2, top, bottom - height);
  const positions = [
    { side: "right", x: box.right + gap, y: centeredY, space: right - box.right - gap },
    { side: "left", x: box.left - gap - width, y: centeredY, space: box.left - gap - left },
    { side: "bottom", x: centeredX, y: box.bottom + gap, space: bottom - box.bottom - gap },
    { side: "top", x: centeredX, y: box.top - gap - height, space: box.top - gap - top },
  ];
  const fit = positions.find(({ side, space }) => space >= (side === "left" || side === "right" ? width : height));
  if (fit) return { x: fit.x, y: fit.y, side: fit.side, maxHeight: bottom - top };

  const [, , below, above] = positions;
  if (box !== anchor && Math.max(below.space, above.space) < 110) {
    return cardPosition(viewport, anchor, null, width, height);
  }
  const fallback = below.space >= above.space ? below : above;
  const maxHeight = Math.max(0, fallback.space);
  return { x: centeredX, y: fallback === above ? Math.max(top, box.top - gap - maxHeight) : below.y,
    side: fallback.side, maxHeight };
}

export default function useTutorialPlacement(rootRef, cardRef, selectors, dialogTargets) {
  const [layout, setLayout] = useState(null);
  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    let frame;
    let previous;
    let observedTarget;
    let observedCard;
    let focused;
    const viewportApi = window.visualViewport;
    const resize = new ResizeObserver(schedule);
    function schedule() {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    }
    function update() {
      const viewport = {
        left: viewportApi?.offsetLeft ?? 0, top: viewportApi?.offsetTop ?? 0,
        right: (viewportApi?.offsetLeft ?? 0) + (viewportApi?.width ?? innerWidth),
        bottom: (viewportApi?.offsetTop ?? 0) + (viewportApi?.height ?? innerHeight),
      };
      const modal = [...root.querySelectorAll("dialog:modal")].at(-1);
      const slot = modal && [...modal.querySelectorAll("[data-tutorial-slot]")]
        .find(element => element.closest("dialog") === modal);
      const match = modal ? slot && findTarget(modal, dialogTargets, viewport) : findTarget(root, selectors, viewport);
      const target = match?.element;
      const card = cardRef.current;
      if (observedTarget !== target) {
        if (observedTarget) resize.unobserve(observedTarget);
        if (target) resize.observe(target);
        observedTarget = target;
      }
      if (observedCard !== card) {
        if (observedCard) resize.unobserve(observedCard);
        if (card) resize.observe(card);
        observedCard = card;
      }
      if (focused !== (slot && target)) {
        focused?.removeAttribute("data-tutorial-focus");
        focused = slot && target;
        focused?.setAttribute("data-tutorial-focus", "");
      }
      const width = Math.min(324, viewport.right - viewport.left - margin * 2);
      const box = match?.box;
      const protectedBox = target && visibleBox(target.closest("[data-tutorial-protect]"), viewport);
      const height = card ? Math.max(card.offsetHeight, card.scrollHeight + 2) : 200;
      const narrowInspector = !modal && viewport.right - viewport.left <= 620 && target?.closest("#workbench-inspector");
      const canvas = narrowInspector && visibleBox(root.querySelector("#workbench-preview .viewer"), viewport);
      const viewTabs = canvas && visibleBox(root.querySelector(".cad-workspace:not([hidden]) .thread-header"), viewport);
      const dockTop = Math.max(viewport.top + margin, (viewTabs?.bottom ?? viewport.top) + 5);
      const dockHeight = canvas ? canvas.top - 5 - dockTop : 0;
      const compact = dockHeight >= 72;
      const modalBox = slot && box && visibleBox(modal, viewport);
      const modalSideSpace = modalBox && Math.max(modalBox.left - viewport.left, viewport.right - modalBox.right) - margin - gap;
      const docked = Boolean(slot && !(modalSideSpace >= width));
      let position = cardPosition(viewport, box, modalBox || protectedBox, width, height);
      if (compact) position = { x: viewport.right - width - margin, y: dockTop, maxHeight: dockHeight };
      const key = JSON.stringify([box, position, width, compact, docked, Boolean(modal)]);
      if (previous?.key === key && previous.slot === slot) return;
      previous = { key, slot };
      setLayout({ slot, docked, paused: Boolean(modal && !slot), box, width, compact, ...position });
    }
    const changes = new MutationObserver(schedule);
    changes.observe(root, { subtree: true, childList: true, characterData: true, attributes: true,
      attributeFilter: ["open", "hidden", "class", "data-view", "disabled", "aria-expanded", "data-tutorial-target"] });
    changes.observe(document.documentElement, { attributes: true });
    resize.observe(root);
    window.addEventListener("scroll", schedule, true);
    window.addEventListener("resize", schedule);
    viewportApi?.addEventListener("resize", schedule);
    viewportApi?.addEventListener("scroll", schedule);
    root.addEventListener("transitionend", schedule);
    update();
    return () => {
      cancelAnimationFrame(frame);
      focused?.removeAttribute("data-tutorial-focus");
      changes.disconnect();
      resize.disconnect();
      window.removeEventListener("scroll", schedule, true);
      window.removeEventListener("resize", schedule);
      viewportApi?.removeEventListener("resize", schedule);
      viewportApi?.removeEventListener("scroll", schedule);
      root.removeEventListener("transitionend", schedule);
    };
  }, [rootRef, cardRef, selectors, dialogTargets]);
  return layout;
}
