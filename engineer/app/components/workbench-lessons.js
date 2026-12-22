"use client";

import { useMemo } from "react";
import Button from "./ui/button";
import Badge from "./ui/badge";
import TutorialWalkthrough from "./tutorial-walkthrough";
import { workbenchTutorialChapters } from "../lib/workbench-tutorial-chapters";

const directory = [{ title: "选择一个章节", targets: ["workspace-tutorial", "chat-toggle"] }];
const fileTargets = ["file-filter", "workspace", "files-toggle"];
const fileLesson = [
  { title: "找到工程文件", targets: fileTargets, dialogTargets: fileTargets,
    description: "打开「工程文件」，可以查看当前工作区的文件。用搜索框缩小范围，或先选择工作区目录。" },
  { title: "预览工程文件", targets: ["file-open", ...fileTargets], dialogTargets: ["file-open", ...fileTargets],
    description: "点击文件名，右侧会显示预览。窄屏会切换到「图纸」视图，可从「工程文件」返回列表。" },
  { title: "引用到当前对话", targets: ["file-reference", "draft-references", ...fileTargets], dialogTargets: ["file-reference", ...fileTargets],
    description: "点文件右侧的引用按钮。文本文件可直接勾选，随后会出现在对话输入框上方。" },
  { title: "核对待发送的引用", targets: ["draft-references", "input", "chat-toggle"],
    description: "在输入框上方核对已引用的文件，再说明要用它做什么。准备好后由你发送。" },
];
const drawingFallback = ["open-dwg", "preview-toggle"];
const entityTargets = ["entity-list", "inspector-heading", "entities", ...drawingFallback];
const componentEntry = ["components-open", "files-toggle"];
const componentSearch = ["components-search", "components-sources"];
const componentLesson = [
  { title: "打开组件库", targets: componentEntry, dialogTargets: ["components-open", "components-sources", "components-search"],
    description: "打开「工程文件」，点击「组件库」，浏览当前可用的 AutoCAD 图块。" },
  { title: "筛选和搜索组件", targets: componentEntry, dialogTargets: [...componentSearch, "components-open"],
    description: "按来源筛选内置、用户或当前项目组件。可用名称、规格或组件 ID 搜索，结果较多时可在底部翻页。" },
  { title: "复制指定组件的引用", targets: componentEntry, dialogTargets: ["components-copy", ...componentSearch, "components-open"],
    description: "点击缩略图查看大图，可用方向键切换本页组件。核对名称、规格和来源后，点击「复制引用」。遇到同名组件时，用 ID 确认你选的是哪一个。" },
  { title: "在对话中使用组件", targets: ["input", "chat-toggle", ...componentEntry],
    dialogTargets: ["components-close", "workspace-drawer-close"],
    description: "关闭组件库并回到对话，粘贴引用，再说明组件要放在哪里、如何使用。准备好后由你发送。" },
];
const analysisFallback = ["analysis-start", ...drawingFallback];
const analysisLesson = [
  { title: "打开待分析的 DWG", targets: analysisFallback,
    description: "先打开项目中的 DWG，或预览已生成的图纸。工作台显示图纸后即可使用「分析图纸」。" },
  { title: "生成图纸分析报告", targets: ["analysis-summary", ...analysisFallback],
    description: "点击「分析图纸」，完成后可看到单位、图层数和实体数。分析以只读方式检查图纸。" },
  { title: "查看报告明细", targets: ["analysis-report-open", ...analysisFallback],
    dialogTargets: ["analysis-report-preview", "analysis-report-download"],
    description: "分析完成后点「查看报告」，在表格预览里核对图层和图元明细。" },
  { title: "下载 Excel 报告", targets: ["analysis-download", "analysis-report-open", ...analysisFallback],
    dialogTargets: ["analysis-report-download", "analysis-report-preview"],
    description: "可从分析摘要直接下载 Excel，也可在报告弹窗底部下载。" },
];
const acceptanceEntry = ["acceptance-open", "task-results-tab", "task-overview", "chat-toggle"];
const acceptanceReport = ["acceptance-item", "acceptance-counts", "acceptance-report", "acceptance-view"];
const acceptanceLesson = [
  { title: "找到待查看的 CAD 成果", targets: acceptanceEntry, dialogTargets: ["acceptance-view", "acceptance-counts", "acceptance-report"],
    description: "在已完成图纸的成果卡找「查看验收」，也可从「任务总览」的「成果」进入。" },
  { title: "查看验收统计", targets: acceptanceEntry, dialogTargets: ["acceptance-counts", "acceptance-view", "acceptance-report"],
    description: "打开「查看验收」，先看通过、未通过和待核对的数量。任务在验收阶段失败时，也可查看已有记录。" },
  { title: "对照预期与实测", targets: acceptanceEntry, dialogTargets: acceptanceReport,
    description: "逐项对照要求和实测值，重点查看未通过项、待核对项以及成果参数版本。" },
  { title: "核对并下载对应的图纸", targets: ["acceptance-delivery", ...acceptanceEntry],
    dialogTargets: ["acceptance-drawing", ...acceptanceReport],
    description: "可在验收窗口打开对应图纸。回到成果卡后，使用「下载」保存 DWG。" },
];
const fixedLessons = { components: componentLesson, analysis: analysisLesson, acceptance: acceptanceLesson };

export default function WorkbenchLessons({ rootRef, chapter, step, onStep, onChapter, onClose, onComplete,
  completed, resume, onResume, fileOpen, hasFiles, drawingOpen, entityInChat, sample, openSample, nextChapter }) {
  const fileSteps = useMemo(() => {
    const preview = fileOpen ? { ...fileLesson[1], targets: ["file-open", "preview-header", ...fileTargets] } : fileLesson[1];
    const reference = hasFiles ? fileLesson[2] : { ...fileLesson[2],
      description: "工作区有文件后，点击文件右侧的引用按钮，或勾选文本文件。可以先选择一个已有文件的文件夹。" };
    return [fileLesson[0], preview, reference, fileLesson[3]];
  }, [fileOpen, hasFiles]);
  const drawingSteps = useMemo(() => [
    { title: "打开一张图纸", targets: drawingOpen ? ["preview-header", ...drawingFallback] : drawingFallback,
      description: "可在「图纸」视图打开 DWG，或从工程文件列表点开一张图纸。也可以用内置示例练习。" },
    { title: "缩放并恢复视图", targets: ["drawing-zoom", ...drawingFallback],
      description: "用加减按钮或滚轮缩放，点击比例数值可选常用比例。最右侧的按钮可恢复初始视图。" },
    { title: "查看图元信息", targets: entityTargets,
      description: "打开「图元信息」，可按类型、图层筛选，也可以在列表里搜索图元。",
      compactDescription: "用搜索或筛选找到图元。" },
    { title: "定位与引用图元", targets: entityInChat ? ["draft-references", "input", ...entityTargets]
      : ["entity-reference", "entity-detail", ...entityTargets],
      description: entityInChat ? "在输入框上方核对引用的图元，再说明你想检查或修改的内容。"
        : sample ? "选中一条记录，观察它在画布上的高亮位置。打开自己的 DWG 后，还可把对应图元引用到对话。"
        : "选中一条记录即可在画布上定位。需要助手处理时，点「引用到对话」，再描述要检查或修改的内容。",
      compactDescription: sample ? "点选图元，查看画布高亮。" : "选中图元后可定位或引用。" },
  ].map((item, index) => sample || (drawingOpen && index > 0) ? item : { ...item,
    actions: <Button size="sm" variant="ghost" onClick={openSample}>打开内置示例</Button>,
  }), [drawingOpen, entityInChat, sample, openSample]);

  if (chapter === "chapters") {
    const resumeChapter = workbenchTutorialChapters.find(item => item.id === resume?.chapter);
    return <TutorialWalkthrough rootRef={rootRef} label="工作台教程" lesson={directory} onClose={onClose}>
      <p>已完成 {completed.length} / {workbenchTutorialChapters.length} 章</p>
      {resumeChapter && <div className="workbench-tutorial-resume">
        <div><strong>{resumeChapter.label}</strong><small>第 {resume.step + 1} 步，共 {resumeChapter.stepCount} 步</small></div>
        <Button size="sm" variant="primary" onClick={onResume}>继续学习</Button>
      </div>}
      <div className="workbench-tutorial-chapters">
        {workbenchTutorialChapters.map(item => {
          const done = completed.includes(item.id);
          return <Button key={item.id} size="sm" icon={item.icon}
            title={done ? `从头重看「${item.label}」` : `开始「${item.label}」`} onClick={() => onChapter(item.id)}>
            {item.label}
            {done && <Badge tone="success" className="workbench-tutorial-chapter-status">已完成</Badge>}
          </Button>;
        })}
      </div>
    </TutorialWalkthrough>;
  }

  const lesson = chapter === "files" ? fileSteps : chapter === "drawing" ? drawingSteps : fixedLessons[chapter];
  return <TutorialWalkthrough rootRef={rootRef} label={workbenchTutorialChapters.find(item => item.id === chapter).label}
    lesson={lesson} step={step} onStep={onStep}
    onChapters={() => onChapter("chapters")} onClose={onClose} onComplete={onComplete} nextChapter={nextChapter} />;
}
