# 调用手册

## 运行环境与 Book IR 整形

以下命令在 Yushu 项目根目录执行。已有 `.venv/bin/yushu` 时优先使用；否则用 `uv sync --frozen` 与 `uv run --frozen yushu`。全局 `--data-dir` 必须放在子命令之前。

新书先在单书工作区完成 **Book IR 整形与预审**，不直接修改 `src/yushu/` 源码：

```sh
# 1. 初次解析并输出 Book IR + 异常诊断（不入库、不调用模型）
.venv/bin/yushu parse "/absolute/path/book.epub" -o "/abs/work/ir"

# 2. 若为 PDF 且 diagnostics.json 标出异常页，可直接调 Gemini 视觉自动生成 page-overrides/（或 render-pages 人工核对）
.venv/bin/yushu extract-pages "/absolute/path/book.pdf" --pages 1,20,44 -o "/abs/work/recipe/page-overrides"
.venv/bin/yushu render-pages "/absolute/path/book.pdf" --pages 1,20,44 -o "/abs/work/pages"

# 3. 带单书 recipe 目录重跑 parse（含 recipe.json / page-overrides/ / patches.json / transform.py / theme.css）
.venv/bin/yushu parse "/absolute/path/book.epub" --recipe "/abs/work/recipe" -o "/abs/work/ir"

# 4. 翻译前只读预览 Book IR 结构和图片
.venv/bin/yushu preview-ir "/abs/work/ir" --duration 600

# 5. 结构验收通过后，冻结导入稳定内核
.venv/bin/yushu --data-dir .yushu-data import-ir "/abs/work/ir"
```

先读取已有服务，成功时复用；服务不通时按[恢复手册](recovery.md)核实进程和数据目录，再启动。下文 ID 必须来自当前响应，变量中的示例值需替换。

```sh
yushu_url='http://127.0.0.1:8765'
curl --fail-with-body --silent --show-error "$yushu_url/api/books"
```

如果相同源文件已经导入，读取其状态；文件名或书名相同不等于相同源文件，必要时比对 SHA-256。常规简单书也可直接 `import`，但任何包含特殊排版/首字大 Logo/PDF 疑难页的书都应走 `parse → preview-ir → import-ir`。

`import-ir` / `import` 返回 `book.id`、`sections`、`analysis`、`translation_job`、`epub_export`。重新读取：

```sh
yushu_book_id='从响应取得的书籍ID'
curl --fail-with-body --silent --show-error "$yushu_url/api/books/$yushu_book_id"
```

使用 HTTP 上传时为 `POST /api/books`，原始文件作 body，PDF 用 `Content-Type: application/pdf`，EPUB 用 `application/epub+zip`，`X-Filename` 为 URL 编码的文件名。CLI 导入更便于本地文件路径处理。

## 从结构到样章

请求表中的 `{book}`、`{section}`、`{candidate}` 和 `{job}` 均为当前数据库 ID；无 body 的 POST 不需要伪造 JSON。每次写入后读回对应资源。

| 动作 | 请求 | 读取与验收 |
| --- | --- | --- |
| 确认已审阅结构 | `POST /api/books/{book}/confirm` | `book.structure_confirmed` 为 true |
| 启动整书分析 | `POST /api/books/{book}/analysis/jobs` | 返回 `job.id`；通过 `GET /api/jobs/{job}` 等待 completed，再读书籍的 `analysis` |
| 编辑待定译法 | `PATCH /api/term-candidates/{candidate}`，`{"target_term":"译法"}` | 只保存候选，不会生效 |
| 确认一个候选 | `POST /api/term-candidates/{candidate}/confirm`，`{"target_term":"译法"}` | 直接保存并确认；省略 target_term 时确认已存值 |
| 原子确认一批 | `POST /api/books/{book}/term-candidates/confirm`，`{"candidates":[{"id":"候选ID","target_term":"译法"}]}` | 任一无效则整批回滚；再读 `analysis.candidates` 和 `GET /api/books/{book}/terms` |
| 推荐样章 | `POST /api/books/{book}/recommend` | 返回 `section_id`、`reason`；保存为样章 ID |
| 翻译样章 | `POST /api/sections/{section}/jobs` | 返回 `job.id`；completed 后读 `GET /api/sections/{section}` |

常规 POST 示例：

```sh
curl --fail-with-body --silent --show-error -X POST \
  "$yushu_url/api/books/$yushu_book_id/confirm"
```

有正文的 JSON 先保存到本书目录下的文件，再使用 `--data-binary @文件路径` 和 `Content-Type: application/json`，避免 shell 对译法、引号或反引号做解释。术语需要原文证据；分析仅基于采样，不声称模型已逐句读完整本书。

Web 服务持有 worker 锁时，所有模型任务通过 HTTP API 提交。无服务且确定没有其他 worker 时，CLI 支持：

```sh
.venv/bin/yushu --data-dir .yushu-data analyse-book "$yushu_book_id"
.venv/bin/yushu --data-dir .yushu-data translate-section "$yushu_section_id"
```

CLI 会创建新任务，不能用它代替恢复已有 job。当前没有 `translate-book`、`resume` 或 `export` CLI 子命令。

## 整书、恢复和导出

已完成的译文需要局部纠正时，使用 [定向修订与回退](revisions.md) 的 `POST /api/books/{book}/revisions`，无需模型或整章重译。该手册包含批次 JSON、版本条件、跨位置标题处理、验收和回退命令。

全书启动条件：结构已确认、有分析、推荐样章已经翻译完整、没有 pending 术语。样章“通过”还需 Agent 或用户完成内容审阅；程序只检查样章译文完整性。

```sh
curl --fail-with-body --silent --show-error -X POST \
  "$yushu_url/api/books/$yushu_book_id/translation/jobs"
```

该请求创建新整书任务，按书籍顺序翻译，包括重新翻译样章并保留旧修订。它不是“只补缺失章节”的接口；已有失败任务应恢复原 ID。若没有可恢复 job 但书籍已有大量译文，先核实任务历史和用户目标，避免误触整书重译。

```sh
yushu_job_id='返回的任务ID'
curl --fail-with-body --silent --show-error "$yushu_url/api/jobs/$yushu_job_id"
curl --fail-with-body --silent --show-error -X POST "$yushu_url/api/jobs/$yushu_job_id/resume"
```

先读状态再决定是否调用 resume；它只接受 failed/paused。queued/running 等待现有任务，completed 转验收。`POST /api/jobs/{job}/pause` 对运行中的整书任务登记“本章完成后暂停”；单章运行中不能安全取消。区分当前章未提交和已通过的内部检查点。

已有部分译文、没有可恢复原任务时，可调用 `POST /api/sections/{section}/missing/jobs` 只补当前缺失块。先确认结构，再读取返回的 `job.state.mode=missing` 和 `missing_block_ids`，核对范围符合本次修复。该任务冻结块清单，失败仍恢复相同 ID；不会改写已有译文或整章摘要，新增疑点会并入复核。完成后读回所有原有修订指针和新增译文，确认保留范围；没有缺失块返回 409，不应新建整章翻译来绕过。此接口不能修订已有错译，也不能修复错误原文结构。

监控时读取 `job.status`、`progress`、`error`、`state`；不要只看百分比。按预计调用时长间隔轮询，通常 30–60 秒即可。恢复前后记录同一 job 的游标变化；数据库检查点不属于可直接编辑的恢复参数。

确认书籍 `epub_export.ready=true` 且完成内容检查后，先下载到临时后缀文件，验证响应和 ZIP，再移到最终交付文件，避免错误响应覆盖已有好文件：

书名未译或需校正时，先确认本书没有 queued/running/paused 任务，再 `GET /api/books/{book}` 读取当前 `book.title`。保存原值和选定译名，用 `PATCH /api/books/{book}` 提交 `{"title":"选定中文书名","expected_title":"刚读到的原值"}`，读回确认。接口仅改显示和导出书名，不修改源文件或原文块；旧值不匹配返回 409，不能盲目覆盖。需要回退时把已保存旧值作为 title、当前值作为 expected_title 再调用。变更使旧验收快照失效，须重新导出、验收。

```sh
mkdir -p exports
curl --fail --silent --show-error \
  "$yushu_url/api/books/$yushu_book_id/export.epub" \
  --output "exports/待验收中文版.epub.part"
```

只在下载退出码为 0、文件重新打开并通过验收后命名为最终 `.epub`。同名旧交付保留或使用版本文件名。PDF 图片可能在首次导出时按需渲染；慢不等于失败。`GET export.epub` 会生成新快照，不会自动把它保存到项目 `exports/`。

阅读入口为 `http://127.0.0.1:8765/#/book/{book}`。要验证页面必须实际打开并看到该书；片段路由的 HTTP 200 只证明首页可达。

最终 EPUB 的独立验收入口是 `yushu preview-epub <文件> --duration 600 --report <记录.json>`，无需数据库或模型。实际打开命令输出的 URL，按[交付验收](acceptance.md)查看页面和测试跳转；该限时预览不替代持久阅读入口。
