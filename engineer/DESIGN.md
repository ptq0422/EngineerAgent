# EngineerAgent 前端设计规范

工作台的视觉重心是工程画布和对话输入区。导航使用中性色，翡翠绿用于焦点、状态和图纸细节。浅色主题的主按钮使用炭黑，深色主题使用薄荷绿。

- 颜色和尺寸集中在 `app/style.css` 的 `:root` 与 `[data-theme="dark"]` 两组变量中。
- 顶栏的月亮或太阳按钮切换主题，浏览器通过 `localStorage` 记住选择。
- 面板宽度与上下限由 `app/lib/workbench-layout.mjs` 中的 `panelLimits` 定义，详见 §5.1。

---

## 1. 颜色

### 1.1 品牌色

| Token | 浅色 | 深色 | 用途 |
|---|---|---|---|
| `--brand` | `#16735b` | `#a8ebcc` | 选中指示、焦点、强调图标和链接 |
| `--brand-hover` | `#105d49` | `#bbf4da` | 品牌色悬停状态 |
| `--brand-strong` | `#0a604c` | `#b1efd3` | 品牌色文字（需更高对比时） |
| `--brand-soft` | `#e3f3eb` | `#1d372e` | 选中背景、品牌色浅底、标签底 |
| `--brand-border` | `#a6d6c3` | `#385f51` | 品牌色描边、聚焦边框 |
| `--text-on-brand` | `#ffffff` | `#0c231a` | 落在品牌色背景上的文字 |
| `--action` | `#202523` | `#bcf0d7` | 打开 DWG、发送、保存等主操作 |
| `--action-hover` | `#373e3a` | `#d3f9e7` | 主操作悬停状态 |
| `--action-text` | `#ffffff` | `#0d241b` | 主操作文字和图标 |

### 1.2 表面（从低到高）

| Token | 浅色 | 深色 | 用途 |
|---|---|---|---|
| `--surface-page` | `#f7f8f7` | `#0f1212` | 页面底色，只在最外层用 |
| `--surface-panel` | `#ffffff` | `#171b1a` | 面板、卡片、对话框 |
| `--surface-subtle` | `#f7f8f7` | `#121615` | 面板内的次级区块 |
| `--surface-hover` | `#f0f2f1` | `#202624` | hover 背景、输入框底 |
| `--surface-active` | `#e8ebe9` | `#29312e` | 按下态、当前项 |
| `--workbench-canvas` | `#fafbfa` | `#101514` | 图纸画布底色 |
| `--workbench-grid` | `#dce1dd` | `#2a3530` | 画布点阵 |

层级使用规则：

1. 页面底只用 `--surface-page`
2. 面板、卡片用 `--surface-panel`，不要在面板里再叠白色
3. 面板内部的次级区域（工具条、列表容器）用 `--surface-subtle`
4. 交互反馈优先用 `--surface-hover`，不要用透明度叠加

### 1.3 文字

| Token | 浅色 | 深色 | 用途 |
|---|---|---|---|
| `--text-primary` | `#202422` | `#eef2ef` | 标题、正文、主要信息 |
| `--text-secondary` | `#4c5450` | `#c0c9c4` | 说明文字、次要信息、表头 |
| `--text-tertiary` | `#666f6a` | `#9ea9a4` | 占位符、辅助注释 |
| `--text-quaternary` | `#737b76` | `#909d96` | 禁用态、极弱提示、图标 |

规则：正文不低于 `--text-secondary`，`--text-quaternary` 只用于非关键信息。落在品牌色背景上的文字必须用 `--text-on-brand`，不要用 `--text-primary`。

### 1.4 边框

| Token | 浅色 | 深色 | 用途 |
|---|---|---|---|
| `--border-default` | `#e3e6e4` | `#303633` | 面板、卡片、输入框的常规边框 |
| `--border-subtle` | `#edf0ee` | `#272d2b` | 分隔线、列表项之间 |
| `--border-strong` | `#d1d6d3` | `#414b46` | 需要强调的轮廓、hover 边框 |

### 1.5 状态色

每组三档：主色（文字/图标）、`-soft`（背景）、`-border`（描边）。

| 语义 | 主色（浅/深） | soft（浅/深） | border（浅/深） |
|---|---|---|---|
| `--info` 信息 | `#3c60b8` / `#8aa6f0` | `#eef2ff` / `#1a2338` | `#8096c5` / `#33456e` |
| `--danger` 错误 | `#b42318` / `#f08a7a` | `#fef3f2` / `#2e1a17` | `#f3c6c1` / `#4a2a24` |
| `--warning` 警告 | `#b54708` / `#e0a862` | `#fffaeb` / `#2e2417` | `#f5d9a8` / `#4a3a22` |
| `--success` 成功 | `#067647` / `#6ed3ac` | `#ecfdf3` / `#16302a` | `#a9e2c1` / `#2a5f52` |

### 1.6 其他

| Token | 说明 |
|---|---|
| `--shadow-1` | 输入框、图纸和弹出菜单的浅阴影 |
| `--shadow-2` | 抽屉、对话框等浮层 |
| `--draft-*` | 首页轴测图的线条、剖面与强调色 |
| `--scrollbar` | 滚动条滑块 |
| `--focus-ring` | 键盘聚焦轮廓色，默认指向 `--brand` |

---

## 2. 圆角

| Token | 值 | 用途 |
|---|---|---|
| `--radius-xs` | 4px | 极小标签、徽标 |
| `--radius-sm` | 6px | 按钮、输入框、列表项、小控件 |
| `--radius-md` | 8px | 卡片、工具条容器 |
| `--radius-lg` | 12px | 对话建议、浮出菜单 |
| `--radius-xl` | 16px | 弹窗、资料区域、消息气泡 |
| `--radius-input` | 22px | 对话输入框 |
| `--radius-pill` | 999px | 胶囊按钮、状态标签 |

不要出现 `border-radius: 7px`、`9px` 这类中间值。圆形元素（头像、图标底）用 `50%`。

---

## 3. 间距

| Token | 值 | 典型用途 |
|---|---|---|
| `--space-1` | 4px | 图标与文字之间、紧凑内边距 |
| `--space-2` | 8px | 同组控件间距、列表项内边距 |
| `--space-3` | 12px | 卡片内边距、面板内区块间距 |
| `--space-4` | 16px | 面板内边距、区块之间 |
| `--space-5` | 20px | 顶栏左右内边距 |
| `--space-6` | 24px | 大区块分隔 |
| `--space-8` | 32px | 页面级留白、空状态 |

---

## 4. 字号与行高

| Token | 值 | 用途 |
|---|---|---|
| `--font-size-2xs` | 11px | 计数徽标、极小标签 |
| `--font-size-xs` | 12px | 辅助标签、表头、元信息 |
| `--font-size-sm` | 13px | 按钮、表单、次要正文 |
| `--font-size-base` | 14px | **正文默认** |
| `--font-size-lg` | 16px | 区块标题、卡片标题 |
| `--font-size-xl` | 18px | 面板标题、页面标题 |
| `--font-size-2xl` | 22px | 大标题（少用） |

行高：正文 `--line-height-base`（1.6），紧凑场景 `--line-height-tight`（1.35）。

规则：正文 13–14px，标题 16–20px。不要再出现 `.72rem`、`.85rem` 这类离散值。

---

## 5. 布局与控件尺寸

| Token | 值 | 说明 |
|---|---|---|
| `--topbar-height` | 60px | 工作台宽度不超过 620px 时为 52px |
| `--sidebar-width` | 232px | 项目导航默认宽度 |
| `--file-panel-width` | 244px | 工程文件默认宽度 |
| `--agent-panel-width` | 420px | AI 助手默认宽度 |
| `--inspector-width` | 280px | 图元检查器展开宽度 |
| `--control-height-sm` | 32px | 小按钮、图标按钮 |
| `--control-height-md` | 36px | 工具栏按钮 |
| `--control-height-lg` | 40px | 画布主操作、文件选择 |

### 5.1 工作台布局

首次在桌面端显示项目导航、画布和助手。顶栏品牌和收起按钮共用固定的布局，导航开关和画布最大化都不改变它们的位置。只有项目和对话列表滚动，「知识库」「模板库」「设置」固定在导航底部。窄屏时这三个入口随项目导航进入抽屉。资料页提供「返回工作台」。

点击「工程文件」可在导航与画布之间打开文件栏。文件名搜索与类型筛选可同时使用，切换目录时重置条件。列表保留文件后缀、引用状态和当前预览标记。底部的「保存位置」可展开查看完整路径。

| 窗口宽度 | 默认布局 | 工程文件 |
|---|---|---|
| ≥1281px | 项目导航、画布和助手 | 可固定为第四栏 |
| 1025–1280px | 项目导航、画布和助手 | 抽屉 |
| 821–1024px | 画布和助手并排，项目导航移入抽屉 | 抽屉 |
| ≤820px | 「图纸」「对话」「模型验收」共用一排页签，项目导航移入抽屉 | 抽屉 |

- `app/hooks/use-layout.js` 与 `app/style.css` 共用上述断点。窗口缩小时仅改变显示方式，保留桌面栏宽和开关偏好。
- `panelLimits` 设置各栏的默认宽度与上限、下限。修改默认值时也要同步 CSS 中的宽度变量，保证首帧一致。
- `layoutBootstrap` 在页面显示前读取 `engineering-chat:layout`，设置根元素上的宽度变量和隐藏属性。画布最大化暂时隐藏其余面板，再次点击即可还原。
- `.panel-resizer` 提供 8px 的拖动区域。拖动结束时保存宽度。键盘聚焦分隔条后，用方向键调整 10px，按住 Shift 调整 40px。
- 教程由「使用教程」、问号按钮或 `/?tutorial=1` 打开。

### 5.2 对话与任务展示

对话使用 assistant-ui，主要组件在 `app/components/agent/`。

| 组件 | 职责 |
|---|---|
| `agent-panel.js` | 组合对话、模型验收、工程任务和输入区，切换页签时保留对话状态 |
| `thread-header.js` | 承载视图页签、运行状态、教程和对话设置 |
| `message-list.js` | 渲染消息、快捷任务和回到最新消息按钮 |
| `agent-message.js` | 展示工具调用和正文，按任务配对成果、执行记录与验收入口 |
| `markdown-text.js` | 支持代码复制、表格独立滚动、放大和按制表符分列复制 |
| `workflow-confirmation.js` | 显示填写进度，允许稍后填写 |
| `composer.js` | 支持 1–8 行输入、附件、模型选择、联网搜索、上下文用量与发送或停止 |

`app/lib/task-progress.mjs` 统一推导任务状态和执行阶段。`task-timeline.js` 展示分段进度与可展开的执行记录，`artifact-card.js` 仅提供当前文件可用的操作。

| 阶段 | 依据 |
|---|---|
| 需求分析 | `awaiting_input` 时等待补充，进入确认或执行时任务单已生成 |
| 生成图纸 | `queued` 或 `executing` 时进行中，进入校验或完成时结束 |
| 图纸检查 | 出现 `verifying` 为进行中，`completed` 为完成 |
| 导出文件 | 完成后显示文件名，若有 `result.saveError` 则标明自动保存失败，保留下载入口 |

每次重试从最后一个 `queued` 事件重新计算执行进度和时间。失败或中断时标记最后到达的阶段，后续阶段保持待执行。图纸完成后仍有验收项未通过或待核对时显示「验收待处理」。来源图纸已修订的报告显示「旧版报告」。

回复按 `metadata.custom.engineeringTaskIds` 的顺序展示任务，兼容单个 `engineeringTaskId` 和历史消息的 `cadId`。同一条回复有多张图纸时，按各自的 `task.result.cadId` 关联操作。只有归属明确的图纸使用消息里的保存路径和校验信息。

数据流：`use-thread-tasks.js` 按线程拉 `/api/tasks`，有活跃任务时 1.2s 轮询，并监听 `engineering-task-updated` 事件；结果通过 `ThreadTasks` Context 同时供消息里的进度卡和底部工程任务面板使用，避免两处各自轮询。

---

## 6. 主题机制

浅色是默认值，深色只覆盖颜色，尺寸两套共用。

```css
:root {
  color-scheme: light;
  --brand: #16735b;
  /* 颜色 + 尺寸 */
}

[data-theme="dark"] {
  color-scheme: dark;
  --brand: #a8ebcc;
  /* 只覆盖颜色，不重复定义尺寸 */
}
```

切换流程：

1. `layout.js` 在 `<head>` 内放一段同步脚本，首帧前读取 `localStorage["engineering-chat:theme"]` 并设置 `html[data-theme]`，避免闪白
2. `theme-toggle.js` 负责按钮点击、写入 `localStorage`、跨标签页 `storage` 事件同步
3. 图标与文案由 CSS 依据 `data-theme` 控制显隐，不依赖 React state，避免首帧错位

新增主题色时，两处都要加：`:root` 与 `[data-theme="dark"]`。只加浅色会导致深色下取值失败。

---

## 7. 画布与示例

`app/components/drawing-start.js` 使用 SVG 绘制轴测装配图。图案、引线和剖面服从当前主题。图纸载入后，真实预览沿用 DWG 渲染器的图层和线条设置。

「查看示例」使用内置的 `/samples/tutorial-plate.dwg`，关闭后返回原来的预览。拖入一张 DWG 与点击「打开 DWG」使用相同的导入流程。

单击图纸下方的百分比可选择预设比例。「重置缩放」让图纸重新适应画布，「全部显示」恢复被隐藏的图元。

---

## 8. 使用约定

**要这样做**

```css
.card {
  background: var(--surface-panel);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  padding: var(--space-3);
  color: var(--text-primary);
}
```

**不要这样做**

```css
.card {
  background: #fff;              /* 硬编码 */
  border: 1px solid #e5e9ef;     /* 硬编码 */
  border-radius: 7px;            /* 不在阶梯里 */
  padding: 13px;                 /* 不在阶梯里 */
  color: #182230;                /* 硬编码 */
}
```

其他约定：

1. 不要在组件里用 `rgba()` 临时调透明度，改用 `-soft` / `-hover` 层级
2. 品牌色背景上的文字一律 `--text-on-brand`，不要假设它是白色
3. 阴影用 `--shadow-1` / `--shadow-2`，不要临时写 `box-shadow`
4. 过渡时长用 `--transition-fast`（.14s）/ `--transition-base`（.18s）
5. `prefers-reduced-motion` 下要关闭过渡与位移

---

## 9. 常见修改

改强调色时同步调整两套主题中的 `--brand` 系列变量。主操作的底色和文字分别由 `--action`、`--action-hover` 和 `--action-text` 控制。

**改圆角风格**：改 `--radius-sm/md/lg` 三个值即可覆盖绝大多数控件。

**调整正文大小**：改 `--font-size-base`，按钮类会跟随 `--font-size-sm`。

**加一个状态色**：按「主色 + `-soft` + `-border`」三档成组添加，浅色与深色都要写。

---

## 10. 自检

在 `engineer` 目录运行 `node --test tests/*.test.mjs` 和 `npm run build`。测试覆盖首屏布局与偏好、文件分类、任务重试、保存异常、验收状态和多图纸归属。

手动检查浅色与深色主题，并跨过 1280px、1024px 和 820px 三个断点。收放导航和最大化画布时，核对品牌位置和底部入口。检查文件筛选、示例图纸缩放、对话输入、表格放大和页签键盘操作。将助手栏收窄到 300px，确认宽表仅在表格内滚动，任务核对和执行按钮始终可达。

---

## 11. 已知限制

- 严格 CSP 环境下，`layout.js` 的内联主题脚本需要 nonce，否则会被拦截导致闪白
- 深色模式不跟随系统偏好，默认浅色，由用户手动切换
- CAD 图纸的底色和线色由实际预览格式决定，切换界面主题时保留原始图纸内容。
