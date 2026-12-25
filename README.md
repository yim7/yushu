# 译书（Yushu）

**读懂英文原著，不必迁就粗糙机翻。**

译书是一个**本地优先、段落级可追溯**的中英双语书籍翻译与精读工具。它把英文 EPUB 和文字型 PDF 解析为严格对齐的章节与段落结构，先统一全书核心术语、试译代表性样章，再完成整书高质量翻译。

阅读时默认呈现安静、考究的中文书页；任何时候对译文心存疑问，**点一下段落即可核对严格对应的英文原文**。全书译完后，还可以一键导出干净、可重排的标准中文 EPUB 3 电子书。

![桌面精读与逐段原文核对](docs/images/reader-desktop.png)

---

## 为什么做「译书」

直接把整本英文技术书或学术专著丢给通用机翻工具，通常会撞上四个问题：

1. **术语前后打架**：同一概念在第一章叫「订单流」，第八章变成「指令流量」。
2. **公式、代码与脚注被改坏**：LaTeX / MathML 符号被拆碎，代码变量名被误翻，脚注编号对不上。
3. **没法低成本核对原文**：读到关键定义想看原句，只能回原书大海捞针，或者忍受满屏中英交错的视觉干扰。
4. **多端阅读体验割裂**：桌面浏览器像后台管理页，手机和平板上字号、行宽与目录交互难以单手阅读。

译书围绕「**先定结构与术语，再整书精译，最后安静阅读**」重新设计了整条链路。

---

## 它是怎么工作的

```text
导入 EPUB / PDF ──▶ 确认目录与统一术语 ──▶ 样章试译定调 ──▶ 整书断点续译 ──▶ 多端精读 / 导出中文 EPUB 3
```

### 1. 结构化解析与格式保护
导入英文 `.epub` 或带文字层的 `.pdf` 后，系统将其拆解为规范化的章节、标题层级、正文段落、表格、插图、代码块、双向脚注与原生 MathML 公式。翻译过程中，公式、行内代码与脚注引用全部使用安全占位符锁定，模型无法篡改，并在落盘前逐块执行本地契约校验。

### 2. 整书预分析与统一术语账本
正式开译前，译书先通览全书目录与各章采样段落，提炼全书背景摘要与高影响候选术语。你确认或微调译法后，术语进入**全书术语账本**：全书**首次出现**时自动标注为「中文（English）」，后续章节严格保持同一译名。

![书籍概览与整书术语工作流](docs/images/book-workflow.png)

### 3. 样章把关与断点续译
系统会自动推荐一章结构最丰富的代表性章节作为**样章**。先读一章确认译风与术语合适，再启动整书翻译。翻译任务按分块保存本地检查点——随时暂停、关闭程序或遇到网络波动，恢复后都会从已完成的最后一个分块继续，不会重跑已译内容，也不会写入半截章节。

### 4. 多端精读与标准 EPUB 3 导出
- **桌面与平板横屏**：可折叠章节目录（自动展开当前章内 `4.1 / 4.1.1` 小节大纲并跟随滚动高亮）+ 字数等比缩放的居中书页 + 右侧原文核对侧栏；支持「仅中文 / 中英对照」一键切换、划词高亮与阅读笔记。
- **即点即看双语脚注与插图灯箱**：点击正文角标即刻浮出中英双语页下注卡片，无需翻到章末打断思路；插图支持点击全屏放大，暗夜模式下自动垫上暖色纸底，保护视力且保证黑线图表清晰可读。
- **平板竖屏与手机端**：针对触屏重构了悬浮顶栏、单手拇指底栏、沉浸阅读进度胶囊与中英并列原文核对底抽屉，阅读进度跨设备自动同步。
- **导出中文 EPUB 3**：全书译完后可一键生成标准中文 EPUB 3（完整保留目录、图片、代码、表格、双向脚注与原生 MathML），导入 Apple Books、Kobo 或其他阅读器离线阅读。

![暗夜模式、原生数学公式与代码块](docs/images/reader-night-math.png)

![手机端单手阅读、中英并列核对与外观定制](docs/images/reader-mobile.png)

---

## 5 分钟快速开始

### 环境准备
- **Python 3.11+** 与 [`uv`](https://docs.astral.sh/uv/)
- 一个 **Google Gemini API Key**（通过零外部 SDK 依赖的原生 REST 客户端调用）

### 安装与启动

```bash
# 1. 安装依赖
uv sync

# 2. 创建本地配置文件并填入 GEMINI_API_KEY
cp .env.example .env
chmod 600 .env
```

编辑 `.env`，按需填写密钥与模型（完整参数说明见 [`.env.example`](.env.example)）：

```dotenv
GEMINI_API_KEY=你的_Gemini_API_Key
YUSHU_GEMINI_MODEL=gemini-3.1-pro-preview
YUSHU_GEMINI_VISION_MODEL=gemini-3.8-flash
```

启动本地 Web 服务：

```bash
uv run yushu serve
```

浏览器打开 **<http://127.0.0.1:8765>**，拖入一本英文 `.epub` 或文字型 `.pdf` 即可开始。

> **局域网多端阅读**：若希望在同一 Wi-Fi 下的 iPad 或手机上阅读，可运行 `uv run yushu serve --host 0.0.0.0`。该模式不包含登录鉴权，请仅在可信局域网内使用，不要直接暴露到公网（公网部署请前置 Cloudflare Access 或反向代理鉴权）。

---

## 进阶：复杂排版书籍与命令行工具

版式规整的 EPUB / PDF 可直接在网页端拖入导入。如果遇到**出版社自定义特殊排版的 EPUB**，或含**双栏、章首艺术字、复杂矢量公式页的 PDF**，译书提供了「**先离线整形预览（Book IR + 单书 Recipe），干净后再冻结入库**」的命令行工作流，在单书目录内解决排版怪癖，不花一分翻译 Token：

```bash
# 1. 离线解析为规范化中间稿（Book IR）并查看结构诊断
uv run yushu parse "/path/to/book.pdf" -o work/ir

# 2. 对 PDF 疑难页调用视觉模型提取精确块覆写（或渲染图片人工核查）
uv run yushu extract-pages "/path/to/book.pdf" --pages 1,20,44 -o work/recipe/page-overrides

# 3. 叠加单书 recipe 重新生成 IR，并在浏览器中预览排版效果
uv run yushu parse "/path/to/book.pdf" --recipe work/recipe -o work/ir
uv run yushu preview-ir work/ir --duration 600

# 4. 确认章节、公式、代码与图片完全干净后冻结入库
uv run yushu import-ir work/ir
```

### 常用命令速查

| 命令 | 用途 |
| :--- | :--- |
| `uv run yushu serve` | 启动本地双语 Web 阅读器与后台翻译任务服务 |
| `uv run yushu inspect <file>` | 快速查看书籍章节划分、字数与结构诊断摘要 |
| `uv run yushu parse <file> -o <dir>` | 解析生成可审阅的 Book IR 目录（可配合 `--recipe`） |
| `uv run yushu extract-pages <pdf> -o <dir>` | 使用视觉模型提取 PDF 复杂页或扫描页的精确结构 |
| `uv run yushu preview-ir <ir_dir>` | 在入库花 Token 翻译前，用浏览器预览 IR 实际排版 |
| `uv run yushu import-ir <ir_dir>` | 将审定后的 Book IR 冻结导入本地书库 |
| `uv run yushu analyse-book <book_id>` | 命令行执行整书预分析与候选术语提取 |
| `uv run yushu translate-section <section_id>` | 命令行单独翻译指定章节 |
| `uv run yushu preview-epub <epub>` | 启动临时本地服务预览导出的最终中文 EPUB 3 |
| `uv run yushu audit-book <book_id> --epub <epub>` | 对译文契约、术语、公式、图表与导出包执行只读交付验收 |

---

## 开发与文档索引

本地书籍文件与 SQLite 数据库默认保存在 `.yushu-data/`（已纳入 `.gitignore`，不会进入版本控制）。

若修改了 `web/` 下的前端阅读器代码，重新构建静态产物并运行前后端测试：

```bash
# 前端单测与静态构建（产物输出至 src/yushu/static/）
cd web && pnpm install && pnpm test && pnpm build

# 后端单测、类型检查与代码规范检查
uv run python -m unittest discover -s tests -t .
uv run mypy src/yushu
uv run ruff check src/yushu tests/
```

更多设计与运维细节请参阅：

- **架构边界与核心概念**：[`CLAUDE.md`](CLAUDE.md) · [`UBIQUITOUS_LANGUAGE.md`](UBIQUITOUS_LANGUAGE.md)
- **完整技术规格说明**：[`docs/technical-spec.md`](docs/technical-spec.md)
- **整书精译、定向修订与验收操作手册**：[`skills/yushu-translate/SKILL.md`](skills/yushu-translate/SKILL.md)
