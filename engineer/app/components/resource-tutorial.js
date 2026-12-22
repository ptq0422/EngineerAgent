"use client";

import { useState } from "react";
import Button from "./ui/button";
import TutorialWalkthrough from "./tutorial-walkthrough";

const tutorials = {
  library: {
    label: "资料库教程",
    chapters: [{ id: "search", title: "资料检索", icon: "search", lesson: [
      { title: "选择资料库并按文件名查找", targets: ["knowledge-libraries", "knowledge-query"],
        description: "规范库用于查标准和条款，设计知识库用于查选型手册和设计方法。输入文件名或编号可筛选当前库。" },
      { title: "检索资料正文", targets: ["knowledge-submit", "knowledge-query"],
        description: "输入要查的条款、选型条件或设计问题，然后点击「检索正文」。" },
      { title: "阅读命中片段", targets: ["knowledge-hit", "knowledge-results", "knowledge-files"],
        description: "命中片段可展开，匹配词会高亮。未找到原词的片段会单独提示。可从结果或文件列表下载原文核对。" },
    ] }, { id: "files", title: "上传和删除", icon: "upload", lesson: [
      { title: "上传到当前资料库", targets: ["knowledge-libraries", "knowledge-upload"],
        description: "先选规范库或设计知识库，把文件拖进右侧上传区，也可点「选择文件」。可一次选多份，每份最多 20 MB。" },
      { title: "在文件行删除资料", targets: ["knowledge-file-row", "knowledge-files"],
        description: "将鼠标移到左侧文件行，或用 Tab 聚焦该行，即可显示右侧垃圾桶。触屏上可直接点按，系统会先确认文件名。" },
    ] }],
  },
  templates: {
    label: "模板库教程",
    chapters: [{ id: "bind", title: "模板绑定", icon: "file", lesson: [
      { title: "确认要绑定的对话", targets: ["template-thread"],
        description: "先核对页面标题旁的「当前对话」或「目标对话」。这个对话会使用你接下来选定的模板。" },
      { title: "选择模板类型", targets: ["template-types"],
        description: "绘制工程图时选「AutoCAD 图纸」，制作 Word 文档时选「WPS 文档」。两类模板可以分别绑定。" },
      { title: "找到合适的模板", targets: ["template-option", "template-search"],
        description: "CAD 模板可以点开核对图幅、单位和文件格式。WPS 模板可按名称查找。资源为空时可上传自己的模板。" },
      { title: "绑定到对话", targets: ["template-bind", "template-current", "wps-template-current", "template-types"],
        description: "CAD 在模板详情点「选用于当前对话」，WPS 在模板行点「绑定」。随后确认「当前选用」或「当前绑定」标记。" },
    ] }, { id: "wps-results", title: "WPS 成品", icon: "file", lesson: [
      { title: "确认 WPS 模板", targets: ["wps-template-current", "template-wps-tab"],
        description: "切换到「WPS 文档」，在页面顶部核对当前对话绑定的模板。未绑定时，先从文档模板列表选择一份 DOCX。" },
      { title: "填写文档任务说明", targets: ["wps-instructions", "template-wps-tab"],
        description: "在任务说明中写清要替换或保留的内容，例如「把标题改为设备验收记录，保留正文」。" },
      { title: "创建任务单或文档副本", targets: ["wps-create", "wps-create-heading", "template-wps-tab"],
        description: "根据页面提供的入口，点击「创建任务单」或「创建文档副本」。副本可在 WPS 里独立编辑。" },
      { title: "核对任务或标记完成", targets: ["wps-review", "wps-complete", "wps-task-overview", "wps-create-heading", "template-wps-tab"],
        dialogTargets: ["task-confirm", "task-content"],
        description: "有任务单时，先核对内容再确认执行。走副本流程时，在 WPS 保存后回来点「标记完成」。" },
      { title: "预览并下载 Word 成品", targets: ["wps-download", "wps-preview", "wps-result-open", "wps-results-tab", "wps-task-overview", "template-wps-tab"],
        dialogTargets: ["wps-result-preview", "task-content"],
        description: "成品可在页面结果区或「任务总览 → 成果」中找到。先预览排版与内容，再下载 Word 文件。" },
    ] }],
  },
  settings: {
    label: "设置教程",
    chapters: [{ id: "output", title: "保存位置", icon: "folder", lesson: [
      { title: "查看成果保存位置", targets: ["settings-output-location"],
        description: "有工作区的对话将成果写入工作区。其他对话首次生成成果时，会在这里显示的路径下创建独立文件夹。" },
      { title: "选择默认保存目录", targets: ["settings-output-choose", "settings-output-location"],
        description: "点「选择保存位置」，在系统窗口选好目录。保存后，上方会显示新的路径。" },
      { title: "恢复默认目录", targets: ["settings-output-reset", "settings-output-location"],
        description: "选过自定义目录后，可点击「恢复默认」。恢复后，未选工作区的对话会沿用系统默认位置。" },
    ] }, { id: "cad-resources", title: "CAD 资源管理", icon: "block", lesson: [
      { title: "找到 CAD 资源目录", targets: ["cad-resource-directories"],
        description: "这里分开管理用户组件 DWG、填充图案 PAT 和线型 LIN。先找到要配置的资源类型。" },
      { title: "设置并检查目录", targets: ["cad-resource-choose", "cad-resource-list", "cad-resource-directories"],
        description: "用对应的「选择目录」配置资源路径。可展开填充图案和线型列表，检查已发现的文件。" },
      { title: "校验或登记组件", targets: ["components-open", "cad-resource-directories"],
        dialogTargets: ["components-validation", "components-upload-form", "components-validate", "components-upload"],
        description: "打开「组件库」可校验现有资源，也可上传带命名图块的 DWG 登记组件。可选配同名 .components.json。" },
      { title: "选择要维护的模板档案", targets: ["cad-profile-select", "cad-profile-upload", "cad-profile-heading"],
        dialogTargets: ["components-close"],
        description: "如果组件库仍打开，请先关闭。在「CAD 模板档案」选择模板并查看档案状态。没有模板时可先上传。" },
      { title: "核对并保存模板档案", targets: ["cad-profile-editor", "cad-profile-save", "cad-profile-upload", "cad-profile-heading"],
        dialogTargets: ["components-close"],
        description: "在 JSON 中核对图幅、单位、图层、布局和打印设置。确认修改后，再点击「保存模板档案」。" },
    ] }],
  },
};

export default function ResourceTutorial({ page, rootRef }) {
  const [session, setSession] = useState(null);
  const { label, chapters } = tutorials[page];
  const chapter = chapters.find(item => item.id === session?.chapterId);
  const hasDirectory = chapters.length > 1;
  const close = () => setSession(null);
  const start = chapterId => setSession({ chapterId, step: 0 });
  return <>
    <Button size="sm" icon="books" aria-label={label} aria-expanded={Boolean(session)} data-tutorial-target="resource-tutorial-entry"
      onClick={() => start(hasDirectory ? null : chapters[0].id)}>使用教程</Button>
    {session && chapter && <TutorialWalkthrough key={chapter.id} label={hasDirectory ? chapter.title : label} lesson={chapter.lesson} rootRef={rootRef}
      step={session.step} onStep={step => setSession({ chapterId: chapter.id, step })}
      onChapters={hasDirectory ? () => start(null) : undefined} onClose={close} autoScroll />}
    {session && !chapter && <TutorialWalkthrough label={label} lesson={directory} rootRef={rootRef} onClose={close} autoScroll>
      <div className="workbench-tutorial-chapters">
        {chapters.map(item => <Button key={item.id} size="sm" icon={item.icon} onClick={() => start(item.id)}>{item.title}</Button>)}
      </div>
    </TutorialWalkthrough>}
  </>;
}

const directory = [{ title: "选择一个章节", targets: ["resource-tutorial-entry"] }];
