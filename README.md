# 译书（Yushu）

译书是一个本地优先、段落可追溯的双语书籍阅读器原型。当前版本支持英文 EPUB，以及带文字层、未加密、单栏或版式规整的 PDF：导入后确认书籍结构、执行整书翻译前分析、确认高影响术语、推荐样章并保存追加式译文；阅读时可按段查看原文，并在正文与脚注之间跳转。全书翻译完成后，可从书籍页面导出一份新的、可重排的中文 EPUB。

技术规格和原型边界见：

- [`docs/technical-spec.md`](docs/technical-spec.md)
- [`docs/implementation-plan.md`](docs/implementation-plan.md)
- [`docs/deepseek-ab-test.md`](docs/deepseek-ab-test.md)（历史实测记录）
- [`docs/book-analysis-test.md`](docs/book-analysis-test.md)（历史实测记录）

## 运行环境

- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/)

安装开发环境：

```bash
uv sync
```

## 导入与启动

先通过 **Book IR + 单书 Recipe** 完成解析与结构预审，再冻结导入稳定内核（常规标准书也可直接 `import`）：

```bash
# 1. 通用解析并输出 Book IR 与异常诊断（不入库、不调用模型）
uv run yushu parse "/path/to/book.epub" -o work/ir

# 2. PDF 疑难页可直接用 Gemini 视觉自动生成 page-overrides（或 render-pages 人工查看）
uv run yushu extract-pages "/path/to/book.pdf" --pages 1,20,44 -o work/recipe/page-overrides
uv run yushu render-pages "/path/to/book.pdf" --pages 1,20,44 -o work/pages

# 3. 带单书 recipe 目录重跑 parse，并在翻译前预览结构
uv run yushu parse "/path/to/book.epub" --recipe work/recipe -o work/ir
uv run yushu preview-ir work/ir --duration 600

# 4. 结构干净后冻结入库
uv run yushu import-ir work/ir
```

单书定制目录（`recipe.json`、`page-overrides/pNNN.json`、`patches.json`、`transform.py`、`theme.css`）与核心解析器完全隔离：EPUB 的出版社自定义类名、首字母大 Logo 还原、装饰图忽略，以及 PDF 的章首大图/双栏/复杂公式页，都在单书目录内解决，不改引擎源码。公共出版社预设位于 `presets/`，架构术语与边界见 [`CLAUDE.md`](CLAUDE.md)。

PDF 内置解析器定位为通用文字型 PDF 粗解析（不做 OCR，单文件上限 100 MiB、5,000 页）；复杂排版页面可通过 `page-overrides` 视觉覆写或可插拔 PDF 后端（`yushu.ir.register_pdf_backend`）产出同一份 Book IR。

修复解析器后，尚无译文、术语决定或阅读标记的已导入书籍，可以用 `reparse-book <book_id> --expected-source-sha256 <摘要> --backup <新的备份路径>` 显式重建。命令备份整个数据库并验证完整性；备份失败时重建回滚。原文件和显示书名保留，结构确认及旧分析清除，需要重新审阅。已有成果或本书未结束任务时拒绝重建。操作与整库回退边界见[恢复手册](skills/yushu-translate/references/recovery.md)。

启动阅读器：

```bash
uv run yushu serve
```

浏览器打开 <http://127.0.0.1:8765>。如需同一局域网内的 iPad 访问，可显式运行：

```bash
uv run yushu serve --host 0.0.0.0
```

不要把局域网模式映射到公网。

## 导出中文 EPUB

当所有可翻译章节都有完整译文时，书籍页面会显示“导出 EPUB”。导出文件不是对原 EPUB 的 DOM/CSS 回写，也不会复刻 PDF 版面；它从译书的规范化章节、内容块和当前译文重新生成统一的 EPUB 3，并保留目录、图片、代码、表格、脚注链接和受支持的 MathML。PDF 图片若尚未缓存，会在第一次导出时按需生成，因此大型 PDF 可能需要等待较久。

当前导出使用最新译文快照；后续修改译文后可以随时重新导出。全书仍有未译块（包含表题）时，页面会说明原因，下载接口也会拒绝生成残缺文件。表题作为独立可译块保存，导出回表格的 caption，并保留其中的 MathML。列表统一输出为无序列表；导出目标是个人阅读，不承诺还原原书版式。

需要中文书名时，读取 `GET /api/books/{book_id}` 的当前 `book.title`，保存旧值后调用 `PATCH /api/books/{book_id}`，正文为 `{"title":"中文书名","expected_title":"当前书名"}`。该接口仅修改显示和导出书名，拒绝覆盖已变化的旧值或修改仍有排队、运行、暂停任务的书籍；源文件及译文保持不变。读回后重新导出验收。回退使用同一接口，将旧值写回，并以修改后的书名作为 expected_title。

## 对已有译文做交付验收

```bash
uv run yushu --data-dir .yushu-data audit-book <book_id> \
  --epub "/absolute/path/中文版.epub" > audit.json
```

该命令只读数据库快照、源文件和指定交付文件，不初始化数据库、不加载 `.env`、不调用模型、不重新导出。数据目录使用显式 `--data-dir`、进程环境 `YUSHU_DATA_DIR` 或默认 `.yushu-data`。JSON 报告记录内容快照及文件 SHA-256、稳定问题 ID 和源位置。它检查当前译文契约、正文/代码对应、图片解码与源资产一致性、表格内容及合并属性、脚注往返、MathML 内容、EPUB 包结构及链接，并列出解析和分析风险。PDF 图片核对相对于缓存裁图；裁切完整性、原文解析关系、翻译语义和实际排版仍需按报告复核。

退出码：`0` 表示程序检查及所提供的人工复核记录均已通过；`1` 表示检查失败或复核记录失效；`2` 表示仍需复核或超出支持范围（参数错误也使用 argparse 的退出码 2，应同时查看 JSON/标准错误）。没有完整复核记录时不会仅凭机械检查返回 0。

复核后可增加 `--review review.json` 重新验收。记录格式和各层完成标准见 [skill 交付验收](skills/yushu-translate/references/acceptance.md)。程序验证记录绑定关系和证据文件摘要，人工判断的正确性仍由复核者负责。程序失败不能用人工结论豁免；原文、译文、术语或交付文件变化后，需要重新核对证据。

对已有部分译文的章节，`POST /api/sections/{section_id}/missing/jobs` 只冻结并翻译当前缺失块。返回的 `job.state.mode` 为 `missing`，`missing_block_ids` 列出范围；失败后恢复同一 job。已有译文和整章摘要不会被覆盖，补译产生的疑点仍保留；目标块出现新修订时任务拒绝覆盖。旧 EPUB 表题结构升级及备份/恢复步骤见 [恢复手册](skills/yushu-translate/references/recovery.md)。

已有译文的局部校对可通过 `POST /api/books/{book_id}/revisions` 原子追加修订；要求每块当前修订 ID，并合并验证受影响整章的术语/代码/公式/表格契约。回退以历史修订作为新版本，旧记录保留；不调用模型。完整请求、冲突处理与重新验收见[定向修订与回退](skills/yushu-translate/references/revisions.md)。

通过 skill（[`skills/yushu-translate/SKILL.md`](skills/yushu-translate/SKILL.md)）执行时，按“探书诊断 → 单书 Recipe 整形与 `preview-ir` → `import-ir` 冻结入库翻译 → 交付验收”四阶段推进；单书排版差异留在单书工作区，不修改核心源码。

已有译文的源结构修复可使用 `migrate-book BOOK --expected-source-sha256 SHA --destination NEW_DIR`。原书库只读，新目录保存原库快照、重新解析结果和复用/失效清单；结构和交付须重新验收。失败目录禁止初始化，回退使用原 data-dir。完整调用、补译与回退步骤见[源结构迁移](skills/yushu-translate/references/migration.md)。

## 预览最终 EPUB

验收最终 EPUB 的视觉和链接可使用限时本地预览：

```bash
uv run yushu preview-epub "/absolute/path/中文版.epub" --duration 600 --report preview.json
```

打开命令输出的目录 URL。预览只读取启动时的文件快照，无需数据库或模型，十分钟后自动关闭；记录包含文件摘要。中文、图片、代码、表格、公式及脚注仍需实际查看并测试跳转。浏览器滚动预览不代表所有 EPUB 阅读器的分页效果，记录文件本身也不代表验收通过。

## 配置真实模型（原生 Gemini REST API）

当前版本统一通过零依赖原生 HTTP 客户端（`src/yushu/gemini_api.py`）调用 Google Gemini REST API（`v1beta/models/{model}:generateContent`），覆盖整书预分析、章节翻译、语义修订和 PDF 疑难页视觉提取（`extract-pages`）。

在项目根目录创建本地配置：

```bash
cp .env.example .env
chmod 600 .env
```

填写 Gemini API Key 及模型配置：

```dotenv
GEMINI_API_KEY=你的密钥
YUSHU_GEMINI_MODEL=gemini-3.1-pro-preview
YUSHU_GEMINI_VISION_MODEL=gemini-3.5-flash
YUSHU_GEMINI_THINKING_LEVEL=low
YUSHU_MAX_OUTPUT_TOKENS=65536
YUSHU_CONTEXT_WINDOW_TOKENS=272000
YUSHU_CHUNK_COOLDOWN_SECONDS=10
```

如使用自建反代端点，必须同时显式设置 `YUSHU_GEMINI_BASE_URL` 和 `YUSHU_GEMINI_API_KEY`（不会把官方 `GEMINI_API_KEY` 发给第三方，且拒绝所有 HTTP 重定向）。密钥只由本地 Python 服务读取并放入 `x-goog-api-key` 请求头，不会发送给浏览器或写入 SQLite。

请求统一使用严格 `responseMimeType: "application/json"` + `responseJsonSchema`，并将跨章不变的翻译契约、目录和整书分析置前以命中 Gemini 自动隐式缓存；返回时过滤 `thought` 片段，本地仍完整校验块 ID、顺序、脚注/代码/公式 token、术语首次标注和表格形状。

仅对 `429`、`502`、`503`、`504` 及响应体传输中断做有限退避重试（默认最多 3 次）；可定位到具体块的局部校验错误由 worker 触发最多 2 次定向语义修订。服务默认只监听本机；`--host 0.0.0.0` 模式无鉴权，切勿映射到公网。

## 整书预分析与术语确认

确认目录结构后，可在结构页启动整书翻译前分析，也可使用 CLI：

```bash
uv run yushu analyse-book <book_id>
# 或为本次任务显式选择：--model gemini-3.5-flash
```

分析包包含全书目录，以及每章有限的标题和正文证据；它不会假装读过未采样的内容。模型返回的摘要、翻译原则、风险和术语都属于派生建议。术语候选先保持“待确认”状态；返回后，本地会在整本不可变原文中用大小写不敏感的完整词匹配查找证据，并重新绑定模型选错的证据块。词序和词形必须一致，不做模糊语义替换。这一步不会把额外正文再次发送给模型。书中不存在的单个候选会被隔离并显示校验警告，不会进入术语账本，也不会让其余有效分析作废。待确认译法可先编辑、保存和比较，保存不会使它生效；只有用户确认后，候选才进入术语账本和章节 Context Pack。直接确认输入框中的新译法也会原子保存该值，不要求先点一次“保存译法”。分析页也可将当前编辑框中的全部有效候选一次性原子确认；任一候选无效时整批回滚，不会留下半确认状态。

对应 HTTP 接口为：

```text
POST /api/books/{book_id}/analysis/jobs
PATCH /api/term-candidates/{candidate_id}
POST /api/term-candidates/{candidate_id}/confirm
POST /api/books/{book_id}/term-candidates/confirm
```

确认术语时，系统先按章节和块顺序扫描正文；只有正文从未出现该术语时，才扫描前言、目录和附录，确定最早出现的原文块。章节译文只允许在该块写作“中文（英文）”，之后只写中文；本地校验会拒绝遗漏、重复或位置错误的英文标注。

EPUB 脚注引用会规范化为 `[[fnref:...]]` token。模型必须原样保留每个 token 一次，阅读器再将其渲染为上标，并提供正文到脚注及脚注返回正文的跳转。脚注数字不作为普通正文交给模型翻译。

若书籍是在脚注结构升级前导入的，重新导入同一个 EPUB 即可刷新规范化 metadata；块 ID、既有译文版本和历史记录保持不变，缺少 token 的旧译文会显示兼容风险提示。

EPUB 中受支持的 MathML 会按原式渲染：行间公式不会拆成逐字符正文，行内公式和表格单元格公式使用 `[[math:...]]` token 在翻译期间保持原样。解析器只保存经过白名单净化的 MathML；遇到不支持的结构会回退到原书 `alttext`，不会注入原始标记。重复导入同一本书会保留稳定块 ID 和全部译文历史；已有行内或表格译文需要通过语义重译生成带公式 token 的新修订，缺少表格单元格 token 时会显示待复核风险。阅读器只在 token 明确存在的位置渲染公式，不会根据 `fallback_text` 猜测译文位置，也不做字符串替换。

官方参考：

- [OpenAI API Key](https://platform.openai.com/api-keys)
- [Responses API](https://developers.openai.com/api/docs/guides/migrate-to-responses)
- [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs)
- [GPT-5.6 Sol](https://developers.openai.com/api/docs/models/gpt-5.6-sol)

## 翻译命令与历史 A/B

推荐样章完成后，阅读页会显示“样章通过，开始整书翻译”。整书任务从目录第一项开始按顺序翻译所有可翻译章节，正式运行到样章时会重新翻译并保留原样章修订。任务状态和当前章节游标持久化到本地数据库；可以请求“本章完成后暂停”，但不会中断已经发出的当前模型调用。每个通过本地校验的连续分块都会保存内部检查点；恢复暂停、失败或服务中断的原任务时，会复用与当前模型、容量、提示上下文、术语和翻译计划完全匹配的连续前缀，只请求剩余分块。任一条件变化或检查点损坏都会从首个不匹配处丢弃后缀。整章译文仍只在所有分块通过最终校验后一次提交，不会出现半章正文。

对应 HTTP 接口为：

```text
POST /api/books/{book_id}/translation/jobs
POST /api/jobs/{job_id}/pause
POST /api/jobs/{job_id}/resume
```

翻译一个章节：

```bash
uv run yushu translate-section <section_id>
# 可选：--model <端点支持的模型名>
```

结果保存为追加式修订，供应商限定的模型名、Token 和耗时写入 `model_calls`，例如官方端点的 `openai:gpt-5.6-sol` 或自定义端点的 `openai-compatible:third-party-model`，便于以后区分 API 成本；自定义 Base URL 不会入库。有限语义修订之外的失败会停在当前章节，由用户检查错误并决定是否恢复原任务。

为降低连续请求触发上游限流或网关故障的概率，同一翻译任务的相邻真实模型请求之间默认等待 120 秒，覆盖跨章节初译和语义修订；第一请求与检查点命中不等待，最后一次结果之后不额外等待。可用 `YUSHU_CHUNK_COOLDOWN_SECONDS` 调整，设为 `0` 可关闭。等待可在服务停止时中断，已保存检查点不会丢失。

同一数据库同时只允许一个任务 worker。服务启动或 CLI 直接执行模型任务时，会先非阻塞取得数据库旁的 `yushu.sqlite3.worker.lock` 文件锁，取得锁后才恢复上次进程遗留的 `running` 任务；第二个服务或 CLI 会明确失败，不会抢占、重排或重复发送任务。停止服务时，锁会一直持有到工作线程及当前模型请求真正退出。模型成功返回后，worker 会先校验并保存分块检查点；停止信号只阻止下一次真实请求，因此即使关闭了分块冷却也不会多发下一块，恢复后可复用已经保存的结果。

若兼容端点没有返回标准 Token usage，输入和输出用量会记为 `0`，含义是“供应商未报告”，不是实际零消耗。

此前 Codex CLI 和 DeepSeek Flash/Pro 的实现与实测仍作为历史基线保留，不代表当前运行时默认配置。模型调用通过窄客户端契约与翻译流程隔离；当前 Web 产品只使用单一服务端 OpenAI-compatible 配置，不提供多供应商选择界面。

## 验证

```bash
uv run python -m unittest discover -v
uv run mypy src/yushu
uv run ruff check .
```

用户书籍、数据库和本地演示译文位于 `.yushu-data/`，不会进入版本控制。
