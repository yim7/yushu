---
name: yushu-translate
description: 当用户要求用 Yushu 翻译英文 EPUB 或 PDF 成中文 EPUB、继续已有译书任务、或对已有译文做交付验收时使用。不用于仅讨论架构或只做内容摘要的请求。
---

# Yushu 译书工作流

核心分工：**Yushu 稳定内核**负责翻译账本、术语契约、检查点、定向修订、阅读器和 EPUB 3 导出；**单书 Recipe** 处理每本书自己的排版特性（出版社 CSS、首字母大 Logo、PDF 疑难页、单书样式）；**Agent** 负责探书诊断、编写单书 Recipe 直到 Book IR 干净、驱动翻译并做交付验收。

**硬性原则：不为单本书的排版怪癖修改 `src/yushu/` 解析器源码。** 全部单书定制放在本书独立工作区，走 `Book IR` 冻结入库。

## 定位与事实源

- Yushu 项目根目录含 `pyproject.toml` 和 `src/yushu/web.py`（本机通常在 `/Users/yim/github/yushu`）。命令参考 [调用手册](references/operations.md)。
- 源文件、Book IR、数据库及 job 是事实源；恢复旧书先读已有状态，只验收已有译文直接进入步骤 4 且不触发重译或改库。

## 四阶段推进

每阶段满足完成标准后再进入下一阶段；恢复旧书从第一个未完成阶段继续。

### 1. 探书诊断（Inspect）
- 为本书建工作区（如 `<work_dir>/recipe/`、`<work_dir>/ir/`），运行：
  `yushu parse "<source>" -o "<work_dir>/ir"`
- 读取生成的 `diagnostics.json` 和 `book.ir.json`：
  - **EPUB**：查看 `top_classes` 和 `suspected_drop_caps`（首字母大 Logo 图片、自定义标题/代码/图注类、装饰分隔元素）。
  - **PDF**：查看 `flagged_pages`（章首页、无文字页、疑似双栏页、疑似首字下沉/残缺页、密集图形页、CID 乱码页）。
- **完成标准**：明确本书全部排版异常点清单；加密、扫描件或超出范围的输入直接给出边界结论。

### 2. 单书整形与 IR 预审（Craft IR）
在花任何翻译 token 前，只在 `<work_dir>/recipe/` 内迭代，直到结构 100% 干净：
- **EPUB 定制**：优先对照 `presets/` 复用公共预设，写 `recipe.json` 的 `epub` 字段（`heading_classes`、`code_classes`、`caption_classes`、`ignore_classes`、`drop_cap_classes`）。
- **PDF 疑难页**：对 `flagged_pages` 可直接用 `yushu extract-pages "<source.pdf>" --pages <list> -o "<work_dir>/recipe/page-overrides"` 调 Gemini 视觉自动生成 `pNNNN.json`（含 `crop_bbox`）；需要人工精修时辅以 `yushu render-pages` 查看原页并微调 JSON。
- **极少孤例与样式**：在 `recipe/patches.json` 写声明式修补（`merge_blocks`、`replace_block_text`、`set_section_title`、`drop_block`、`insert_block` 等）；声明式覆盖不到时写 `recipe/transform.py` 暴露 `transform(book)`；单书视觉微调放 `recipe/theme.css`。
- 重跑 `yushu parse "<source>" --recipe "<work_dir>/recipe" -o "<work_dir>/ir"`，并通过 `yushu preview-ir "<work_dir>/ir"` 抽查目录、首字、代码、图片与图注。
- **完成标准**：`book.ir.json` 章节顺序、角色、标题、代码与图文均干净，预览无结构缺损。

### 3. 稳定内核翻译（Translate）
- 冻结入库：`yushu --data-dir .yushu-data import-ir "<work_dir>/ir"`（读回 `book_id` 与章节清单）。
- 按 [调用手册](references/operations.md) 顺序推进：确认结构 → 整书预分析与术语确认 → 推荐样章试译与抽查 → 创建一次整书 job 并跟踪至 `completed`。
- 遇网络中断、服务重启或分块校验失败，见 [恢复手册](references/recovery.md) 优先恢复原 job（相同故障不盲目无限重试）。
- **完成标准**：整书 job `completed`，逐章逐块当前译文完整。

### 4. 导出与交付验收（Deliver）
- 导出中文 EPUB，按 [交付验收](references/acceptance.md) 执行只读 `audit-book` 与 `preview-epub` 视觉/跳转抽查。
- 源结构正确但译文或跨位置标题需纠正时，走 [定向修订](references/revisions.md) 原子追加修订并重新导出；已入库后确需改结构时见 [源结构迁移](references/migration.md)。
- **完成标准**：`audit-book` 机械检查零失败、语义与视觉抽查有实际证据记录，交付回复中分别说明已核验项与已知限制。
