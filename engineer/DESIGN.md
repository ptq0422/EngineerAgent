# CadAgent 前端设计规范

本文件是工程工作台前端的视觉与尺寸约定。所有取值集中在 `app/style.css` 顶部的 token 块，组件规则只引用变量，不写死具体数值。

- 唯一来源：`app/style.css` 的 `:root`（浅色）与 `[data-theme="dark"]`（深色）
- 主题机制：`html[data-theme="dark"]`，由顶栏「深色 / 浅色」按钮切换，选择保存在 `localStorage`
- 原则：**改主色、边框、文字、圆角、字号、布局尺寸，只改变量**；用户可调的栏宽由 `use-layout.js` 的 `limits` 决定（见 §5.1）

---

## 1. 颜色

### 1.1 品牌色

| Token | 浅色 | 深色 | 用途 |
|---|---|---|---|
| `--brand` | `#16856f` | `#3dbfa0` | 主按钮、选中态、强调图标、链接 |
| `--brand-hover` | `#11705d` | `#52d0b2` | 主按钮 hover |
| `--brand-strong` | `#0f5f4f` | `#6fe0c2` | 品牌色文字（需更高对比时） |
| `--brand-soft` | `#e9f5f1` | `#12302a` | 选中背景、品牌色浅底、标签底 |
| `--brand-border` | `#b9e0d6` | `#2a5f52` | 品牌色描边、聚焦边框 |
| `--text-on-brand` | `#ffffff` | `#06120e` | 落在品牌色背景上的文字 |

### 1.2 表面（从低到高）

| Token | 浅色 | 深色 | 用途 |
|---|---|---|---|
| `--surface-page` | `#f4f6f8` | `#0b1114` | 页面底色，只在最外层用 |
| `--surface-panel` | `#ffffff` | `#141d21` | 面板、卡片、对话框 |
| `--surface-subtle` | `#fafbfc` | `#172125` | 面板内的次级区块 |
| `--surface-hover` | `#f7f9fa` | `#1b262b` | hover 背景、输入框底 |
| `--surface-active` | `#eef2f5` | `#202c32` | 按下态、当前项 |
| `--cad-canvas` | `#202a32` | `#202a32` | CAD 图纸画布（**已定义，暂未启用**，见 §7） |

层级使用规则：

1. 页面底只用 `--surface-page`
2. 面板、卡片用 `--surface-panel`，不要在面板里再叠白色
3. 面板内部的次级区域（工具条、列表容器）用 `--surface-subtle`
4. 交互反馈优先用 `--surface-hover`，不要用透明度叠加

### 1.3 文字

| Token | 浅色 | 深色 | 用途 |
|---|---|---|---|
| `--text-primary` | `#182230` | `#e3eaf2` | 标题、正文、主要信息 |
| `--text-secondary` | `#667085` | `#9aa7b8` | 说明文字、次要信息、表头 |
| `--text-tertiary` | `#8b95a5` | `#75828f` | 占位符、辅助注释 |
| `--text-quaternary` | `#a9b2c0` | `#5a6675` | 禁用态、极弱提示、图标 |

规则：正文不低于 `--text-secondary`，`--text-quaternary` 只用于非关键信息。落在品牌色背景上的文字必须用 `--text-on-brand`，不要用 `--text-primary`。

### 1.4 边框

| Token | 浅色 | 深色 | 用途 |
|---|---|---|---|
| `--border-default` | `#e5e9ef` | `#263238` | 面板、卡片、输入框的常规边框 |
| `--border-subtle` | `#eef1f5` | `#1d282e` | 分隔线、列表项之间 |
| `--border-strong` | `#d3dae3` | `#35434b` | 需要强调的轮廓、hover 边框 |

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
| `--shadow-1` | 卡片、面板默认阴影 |
| `--shadow-2` | 浮层、输入框聚焦、对话框 |
| `--grid-line` | 画布网格线 |
| `--scrollbar` | 滚动条滑块 |
| `--focus-ring` | 键盘聚焦轮廓色，默认指向 `--brand` |

---

## 2. 圆角

| Token | 值 | 用途 |
|---|---|---|
| `--radius-xs` | 4px | 极小标签、徽标 |
| `--radius-sm` | 6px | 按钮、输入框、列表项、小控件 |
| `--radius-md` | 8px | 卡片、工具条容器 |
| `--radius-lg` | 12px | 面板、对话框、输入区 |
| `--radius-xl` | 16px | 大型浮层（预留） |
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
| `--topbar-height` | 56px | 顶栏高度 |
| `--sidebar-width` | 220px | 项目导航栏默认宽度 |
| `--file-panel-width` | 240px | 工程文件栏默认宽度 |
| `--agent-panel-width` | 360px | AI 助手栏默认宽度 |
| `--inspector-width` | 280px | 图元检查器展开宽度 |
| `--control-height-sm` | 32px | 小按钮、图标按钮 |
| `--control-height-md` | 36px | 常规按钮（预留） |
| `--control-height-lg` | 40px | 主操作按钮（预留） |

### 5.1 工作台四栏布局

结构：`导航 / 工程文件 / 画布 / AI 助手`，每个面板都带 `.workspace-panel`（边框、圆角、底色、阴影）并包在 `.panel-slot` 里（承载分隔条）。

列宽不写死在 CSS，由 `app/hooks/use-layout.js` 通过 inline `gridTemplateColumns` 下发；上面的 `--sidebar-width` 等 token 只作为默认值来源。

| 能力 | 实现 |
|---|---|
| 折叠面板 | 顶栏 `.layout-switches` 四个按钮，`aria-pressed` 反映状态 |
| 拖拽调宽 | `.panel-resizer`（8px 热区居中在栏间距上），助手栏方向取反 |
| 键盘调宽 | 分隔条 `tabIndex=0`，方向键 ±10px、Shift ±40px，带 `aria-valuenow/min/max` |
| 画布最大化 | 只渲染画布，其余面板让位 |
| 持久化 | `localStorage["engineering-chat:layout"]`，拖拽时 250ms 防抖写入 |

断点行为：

| 宽度 | 布局 |
|---|---|
| ≥1280px | 四栏并排 |
| 1024–1280px | 自动收起文件栏（仍可手动打开） |
| <1024px | `.cad-workspace--stacked` 单列堆叠，页面整体滚动，分隔条隐藏 |

新增面板时：给面板根元素加 `workspace-panel`，包一层 `panel-slot` 并放置 `panel-resizer`，再在 `use-layout.js` 的 `limits` / `defaults` / `visible` 里补一项。

### 5.2 对话与任务展示

组件按职责拆在 `app/components/agent/`，聊天框架仍是 assistant-ui：

| 组件 | 职责 |
|---|---|
| `agent-panel.js` | 右侧容器：装配头部、消息、工程任务、输入区，并拉取一次任务数据 |
| `thread-header.js` | 对话名称、当前项目、运行/待处理状态、设置入口 |
| `message-list.js` | 消息视口与空态；`UserMessage` 也在其中 |
| `agent-message.js` | 助手消息：工具调用 → 正文 → 任务进度 → 产物 → 来源/校验 |
| `composer.js` | 多行输入（2–8 行自适应）、附件、模型、联网搜索、发送/停止 |

配套组件：`tool-call-card.js`（工具调用卡片 + 列表）、`task-timeline.js`（任务进度）、`artifact-card.js`（DWG/文档产物）。

**任务进度只由真实数据推导**，不做乐观填充：

| 阶段 | 依据 |
|---|---|
| 需求分析 | `task.events` 出现 `awaiting_confirmation`；文案取 `plan.geometry.entities` / `plan.rows` |
| 生成图纸 | 出现 `queued`/`executing` 为进行中，出现 `verifying`/`completed` 为完成；文案取 `plan.geometry.stages` |
| 图纸检查 | 出现 `verifying` 为进行中，`completed` 为完成 |
| 导出文件 | 仅 `completed` 时显示 `task.result.filename`，否则写"完成后导出" |

失败或中断时，当前进行中的阶段标红，后续阶段保持待执行。时间戳取自 `task.events` 对应状态的 `at`。

任务与消息的关联：`metadata.custom.engineeringTaskId` 优先；历史消息没有该字段时退回用 `cadId` 匹配 `task.result.cadId`。

数据流：`use-thread-tasks.js` 按线程拉 `/api/tasks`，有活跃任务时 1.2s 轮询，并监听 `engineering-task-updated` 事件；结果通过 `ThreadTasks` Context 同时供消息里的进度卡和底部工程任务面板使用，避免两处各自轮询。

---

## 6. 主题机制

浅色是默认值，深色只覆盖颜色，尺寸两套共用。

```css
:root {
  color-scheme: light;
  --brand: #16856f;
  /* 颜色 + 尺寸 */
}

[data-theme="dark"] {
  color-scheme: dark;
  --brand: #3dbfa0;
  /* 只覆盖颜色，不重复定义尺寸 */
}
```

切换流程：

1. `layout.js` 在 `<head>` 内放一段同步脚本，首帧前读取 `localStorage["engineering-chat:theme"]` 并设置 `html[data-theme]`，避免闪白
2. `theme-toggle.js` 负责按钮点击、写入 `localStorage`、跨标签页 `storage` 事件同步
3. 图标与文案由 CSS 依据 `data-theme` 控制显隐，不依赖 React state，避免首帧错位

新增主题色时，两处都要加：`:root` 与 `[data-theme="dark"]`。只加浅色会导致深色下取值失败。

---

## 7. 未接入的 token

以下已定义但尚未套用到规则，接入前请先确认视觉影响：

| Token | 原因 |
|---|---|
| `--cad-canvas` | DWG 预览是 `<img>` 位图，线条颜色由文件决定。直接铺深色底，白底图纸会变成白色贴片，需用真实图纸验证 |
| `--space-1/3/6/8`、`--control-height-md/lg`、`--radius-xl` | 规范预留，新增组件时优先使用 |
| `--surface-active`、`--warning-border`、`--success-border` | 预留，用于按下态和状态描边 |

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

**改主色**：只改 `--brand`、`--brand-hover`、`--brand-strong`、`--brand-soft`、`--brand-border`（两套主题各一份）。全站按钮、选中态、图标、链接同步生效。

**改圆角风格**：改 `--radius-sm/md/lg` 三个值即可覆盖绝大多数控件。

**调整正文大小**：改 `--font-size-base`，按钮类会跟随 `--font-size-sm`。

**加一个状态色**：按「主色 + `-soft` + `-border`」三档成组添加，浅色与深色都要写。

---

## 10. 自检

提交前跑一遍，确认没有绕开 token：

```bash
# 1. 硬编码色值
grep -nE "#[0-9a-fA-F]{6}" app/style.css | grep -vE "^\s*[0-9]+:\s*--[a-z]"

# 2. 数字圆角
grep -nE "border-radius: [0-9]" app/style.css

# 3. 非阶梯字号
grep -nE "font-size: [0-9.]+(rem|px)" app/style.css
```

**如何判断结果**（当前基线）：

| 命令 | 预期命中 | 说明 |
|---|---|---|
| 1 | 仅 `box-shadow` 中的阴影色（`#20283f0a` 等） | 阴影色不随主题切换，可保留；**除阴影外应为零命中** |
| 2 | `border-radius: 0`、`2px`、`50%` | 画布去圆角、装饰短线、圆形元素属特例 |
| 3 | `42px` | 空状态大图标，刻意保留 |

第 1 条需先排除 `box-shadow` 行再判断。若希望阴影也走变量，可改用 `--shadow-1` / `--shadow-2`。


---

## 11. 已知限制

- 严格 CSP 环境下，`layout.js` 的内联主题脚本需要 nonce，否则会被拦截导致闪白
- 深色模式不跟随系统偏好，默认浅色，由用户手动切换
- CAD 图纸颜色不受主题控制（位图），深色模式下图纸区仍按实际渲染效果呈现
