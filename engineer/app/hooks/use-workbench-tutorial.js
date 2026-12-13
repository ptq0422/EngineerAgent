"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { workbenchTutorialChapters } from "../lib/workbench-tutorial-chapters";

export const tutorialSeenKey = "engineering-chat:tutorial-seen";
const progressKey = "engineering-chat:workbench-tutorial-progress";
const initialState = { ready: false, active: null, completed: [], resume: null };
const chapters = new Map(workbenchTutorialChapters.map(chapter => [chapter.id, chapter]));

function unfinishedLesson(lesson, completed) {
  return chapters.has(lesson?.chapter) && !completed.includes(lesson.chapter) ? lesson : null;
}

function readProgress() {
  try {
    const value = JSON.parse(localStorage.getItem(progressKey) ?? "null");
    const completed = Array.isArray(value?.completed) ? [...new Set(value.completed.filter(id => chapters.has(id)))] : [];
    const resume = unfinishedLesson(value?.resume, completed);
    const chapter = chapters.get(resume?.chapter);
    if (!chapter || !Number.isInteger(resume.step)) return { completed, resume: null };
    return { completed, resume: {
      chapter: chapter.id,
      step: Math.max(0, Math.min(resume.step, chapter.stepCount - 1)),
      threadId: typeof resume.threadId === "string" ? resume.threadId : "",
      startedAt: Number.isFinite(resume.startedAt) ? resume.startedAt : 0,
    } };
  } catch { return { completed: [], resume: null }; }
}

export default function useWorkbenchTutorial(threadId) {
  const [state, setState] = useState(initialState);
  const current = useRef(initialState);

  useEffect(() => {
    function sync() {
      const saved = readProgress();
      const active = current.current.active;
      const next = { ...current.current, ...saved, ready: true, resume: unfinishedLesson(active, saved.completed) ?? saved.resume };
      current.current = next;
      setState(next);
    }
    if (!current.current.ready) sync();
    function onStorage(event) {
      if (event.key === progressKey || event.key === null) sync();
    }
    window.addEventListener("storage", onStorage);
    return () => window.removeEventListener("storage", onStorage);
  }, []);

  const update = useCallback(change => {
    const previous = current.current;
    let next = change(previous);
    if (next === previous) return false;
    if (next.completed !== previous.completed || next.resume !== previous.resume) {
      const completed = [...new Set([...next.completed, ...readProgress().completed])];
      next = { ...next, completed, resume: unfinishedLesson(next.resume, completed) ?? unfinishedLesson(previous.resume, completed) };
      try { localStorage.setItem(progressKey, JSON.stringify({ completed, resume: next.resume })); } catch {}
    }
    current.current = next;
    setState(next);
    return true;
  }, []);

  const openChapter = useCallback((chapter = "intro") => {
    try { localStorage.setItem(tutorialSeenKey, "1"); } catch {}
    const active = { threadId, chapter, step: 0, startedAt: Date.now() };
    update(previous => ({ ...previous, active, resume: unfinishedLesson(active, previous.completed) ?? previous.resume }));
  }, [threadId, update]);

  const openEntry = useCallback(() => {
    const { resume, completed } = current.current;
    openChapter(resume || completed.length ? "chapters" : "intro");
  }, [openChapter]);

  const resumeChapter = useCallback(() => {
    update(previous => {
      if (!previous.resume) return previous;
      const resume = previous.resume;
      const active = resume.threadId === threadId && resume.startedAt ? resume : { ...resume, threadId, startedAt: Date.now() };
      return { ...previous, active, resume: active };
    });
  }, [threadId, update]);

  const move = useCallback((owner, from, to, chapter = "intro") => {
    update(previous => {
      const active = previous.active;
      if (active?.threadId !== owner || active.chapter !== chapter || active.step !== from) return previous;
      const moved = { ...active, step: to };
      return { ...previous, active: moved, resume: unfinishedLesson(moved, previous.completed) ?? previous.resume };
    });
  }, [update]);

  const finish = useCallback((lesson, nextChapter) => {
    return update(previous => {
      const active = previous.active;
      const chapter = chapters.get(active?.chapter);
      if (!chapter || active !== lesson || active.threadId !== threadId || active.step !== chapter.stepCount - 1) return previous;
      const completed = previous.completed.includes(chapter.id) ? previous.completed : [...previous.completed, chapter.id];
      const next = chapters.has(nextChapter) ? { threadId, chapter: nextChapter, step: 0, startedAt: Date.now() } : null;
      return { ...previous, active: next, completed,
        resume: unfinishedLesson(next, completed) ?? unfinishedLesson(previous.resume, completed) };
    });
  }, [threadId, update]);

  const exit = useCallback(() => {
    update(previous => ({ ...previous, active: null }));
  }, [update]);

  return { ...state, openChapter, openEntry, resumeChapter, move, finish, exit };
}
