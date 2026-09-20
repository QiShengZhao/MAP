# 客户端 0.3.0「青花瓷工作台」换皮升级设计

> 日期：2026-08-11
> 范围：`webfront/apps/client/`（React 客户端）+ `client/desktop/`（Tauri 壳）+ 代码内旧域名清理
> 目标：客户端 UI 全面换皮为 shopfront「青花瓷」设计语言；i18n 升级到 20 语言；响应式支持平板/手机；桌面端 0.3.0 发版并切换新域名。

## 1. 背景

- 当前客户端为暗色工作台（`#0f1117` 系 token），结构为「顶栏 + 会话列表 + 对话区 + 右侧面板」，页面含对话/用量/记忆/技能/登录。
- shopfront 已建立完整「青花瓷」视觉语言（釉白底、墨字、钴蓝、玉绿、衬线标题、动效组件）与 20 语言 i18n 体系。
- 旧域名 `www.cabvqfg.kdns.fr` 即将停止，新域名 `www.metaflowing.com` 已在线服务 `/desktop/`。

## 2. 目标

1. 客户端保持现有页面结构与功能，换皮为亮色青花瓷主题。
2. i18n 从 zh-CN/en-US 双语言升级到 20 语言（en 兜底机制）。
3. 平板（640–1024px）与手机（<640px）响应式适配，交互丝滑。
4. 所有页面数据均为真实 API 数据，不引入硬编码示例。
5. 桌面端 Tauri 壳 frontendDist 切换到 `https://www.metaflowing.com/desktop/`，代码中清理所有 `cabvqfg.kdns.fr` 引用。
6. 桌面端版本 0.2.0 → 0.3.0，打 `desktop-v0.3.0` tag 触发 GitHub Actions 三平台构建发布。

## 3. 视觉主题（与 shopfront 保持一致）

从 `webfront/apps/shopfront/tailwind.config.js` 复用 token，替换当前共享暗色 preset：

| token | 值 | 用途 |
|---|---|---|
| `porcelain` | `#FBF9F3` (50: `#FFFFFF`, 100: `#F4F1E9`, 200: `#EAE4D6`) | 页面背景 / 面板 |
| `ink` | `#1C2A3A`（soft `#34465A`, dim `#5B6878`, faint `#8A93A0`） | 文字层级 |
| `cobalt` | 500 `#2E5C9E` 为主（50–900 全套） | 主色 / 强调 / 按钮 / 链接 |
| `jade` | `#3F7D6E` | 成功态（系统就绪、已安装） |
| `err` | `#C0392B` | 错误态 |
| `line` | `#E2E6EC` | 边框 |
| 字体 | 衬线 `Noto Serif SC / Songti SC` 标题 + 无衬线正文 | 与 shop 一致 |
| 圆角/阴影 | `rounded-xl/2xl/3xl`、`shadow-soft/card/lift` | 与 shop 一致 |
| 动效 | `fadeIn` / `slideUp` keyframes | 与 shop 一致 |

**实现方式**：在 `@map/shared/` 新增 `tailwind-preset-porcelain.cjs`（从 shopfront tailwind.config.js 提取的完整 porcelain token 集，供 client 与 shopfront 共用）；`webfront/apps/client/tailwind.config.js` 改为使用该 porcelain preset（不再使用暗色 `@map/shared/tailwind-preset`，原暗色 preset 保留给 console 使用）。shopfront 的 tailwind.config.js 改为复用同一 preset（可选，本次不强改）。`src/index.css` 滚动条样式改亮色。

## 4. 响应式布局

现有三栏（会话列表 240px / 对话区 flex / 侧栏 300px）改造为三档：

### 桌面 ≥1024px
- 三栏全部可见，保持现状布局与宽度。

### 平板 640–1024px
- 会话列表收窄为图标 + 标题（约 180px）。
- 右侧面板（用量/产物/待审批）变为抽屉：顶栏按钮唤起，从右侧滑入（带遮罩），默认收起。

### 手机 <640px
- 单栏：仅对话区。
- 会话列表为左侧抽屉（汉堡按钮唤起）；右侧面板为底部/右侧抽屉。
- 顶栏压缩：工作区选择、语言、用户收敛为图标按钮 + 弹出菜单。
- 触控目标 ≥44×44px；输入区贴底（避开键盘弹起遮挡）。
- 滚动使用原生惯性；`scroll-behavior: smooth`。

### 通用
- 抽屉用 transform 过渡（避免动画掉帧）；遮罩点击/Esc 关闭；`role="dialog"` + `aria-label`。
- 断点统一用 Tailwind `sm` / `md` / `lg`（640 / 768 / 1024）。

## 5. 动效（克制使用）

- 页面切换：`fadeIn` 淡入上滑。
- 卡片/列表：`Reveal` 式级联淡入（复用 shopfront `experience/Reveal` 的轻量实现，或简化为 CSS animation-delay）。
- 用量数字：`CountUp` 滚动（复用 shopfront `ui.tsx` 的 CountUp 逻辑）。
- 消息流式输出：保持现有 useRunStream 行为，不打断滚动、不引入额外重排动画。
- 登录页：无重型动效，仅标题淡入。

## 6. i18n 升级 20 语言

- 复用 shopfront 机制：`LANGS` 20 语种清单（en / zh-CN / zh-TW / ja / ko / de / fr / es / pt / it / nl / ru / pl / sv / tr / ar / th / vi / id / hi）。
- 词典：客户端新增 `src/i18n/` 目录，en 为兜底全量词典；zh-CN 提供完整翻译；其余 18 语种**无独立词典，回退英文**（与 shopfront「只加 EN 兜底字典、其余回退」约定一致）。
- 顶栏语言切换器：从当前 zh-CN/en-US 二态切换改为 `LANGS` 下拉选择。
- RTL：阿拉伯语（ar）时 `document.documentElement.dir = "rtl"`。
- 现有硬编码中文文案（如「智能体对话」「系统就绪」「请先选择工作区」「发送失败」「用量与预算」「产物」「待审批」「新建工作区」等）全部迁入词典。
- localStorage 键沿用客户端现有（不与其他应用冲突）。

## 7. 真实数据

- 对话页：真实 session/message/run 流式接口（现状不变）。
- 用量页：`usageSummary` / `budget` / `budgetForecast` / `billing` 真实接口。
- 记忆页：`listMemories` / `createMemory` / `deleteMemory`。
- 技能页：`listSkills` / `skillCatalog`。
- 侧栏：`budget` / `listArtifacts` / `listApprovals`。
- 所有加载态使用骨架屏（Skeleton）与空态（EmptyState），无任何硬编码示例数据。

## 8. 旧域名停止（代码切换 + 引用清理）

- `client/desktop/src-tauri/tauri.conf.json`：`frontendDist` → `https://www.metaflowing.com/desktop/`。
- `.github/workflows/desktop.yml`：releaseBody 中的 `https://www.cabvqfg.kdns.fr/desktop/` → 新域名。
- 清理代码库内其余 `cabvqfg.kdns.fr` 引用：`backend/app/config.py`（注释/示例值）、`backend/app/main.py`（注释）、`backend/tests/test_console_entries.py`（如有）、`backend/scripts/*.py`（注释）——保留 DNS/服务器侧运维下线动作说明（不在本仓库范围）。
- 注意：Nacos 配置（`backend/scripts/init_nacos_config.py`）如有线上运行配置则需一并确认更新方式（见验证章节）。

## 9. 版本与发布

- `client/desktop/package.json`、`src-tauri/Cargo.toml`、`src-tauri/tauri.conf.json` 版本 0.2.0 → 0.3.0。
- 提交后推送 tag `desktop-v0.3.0` 触发 `.github/workflows/desktop.yml`（macOS ARM/Intel、Windows、Linux 四平台）。
- 验证发布产物可用后，旧域名下线由运维执行（DNS/服务器）。

## 10. 测试与验证

- `webfront/apps/client`: `npm run typecheck`（tsc --noEmit）+ `npm run build`。
- 响应式验证：dev 环境 375px / 768px / 1280px 三档人工走查（对话流式、抽屉开关、语言切换）。
- 后端测试：`backend/tests/` 无新增后端逻辑，若有域名相关断言需同步更新（`test_console_entries.py` 等 grep `cabvqfg` 确认）。
- 桌面端：本地 `npx tauri dev` 确认加载新域名正常；`npm run build` 本地构建冒烟（可选）。
- GitHub Actions：tag 推送后检查四平台产物与 Release。

## 11. 不在范围

- 不改页面结构/功能逻辑（除响应式抽屉化）。
- 不改后端 API。
- 不迁移 shopfront 的重型营销动效（视频背景、Marquee、ScrollyVideo 等）。
- 不做 18 种语言的人工翻译（回退英文）。
