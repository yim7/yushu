# 交付验收

把检查分成源内容覆盖、译文完整性、导出结构、语义与视觉四层。每层记录实际检查范围、失败项及证据；不以历史报告、任务百分比或 `ready=true` 代替当前交付验收。

## 可执行入口与复核闭环

先从项目根目录对实际交付文件运行：

```sh
.venv/bin/yushu --data-dir .yushu-data audit-book "$yushu_book_id" \
  --epub "/absolute/path/中文版.epub" > "/absolute/path/audit.json"
```

命令只读单一数据库事务，不初始化/迁移、不加载 `.env`、不调用模型、不重新导出。未指定 EPUB 时可检查已有数据，但不能得到交付通过结论。退出码 0 为已通过，1 为失败，2 为仍需复核/超出支持；无 JSON 且标准错误有参数提示时是命令输入错误。处理原因，保留原译文后重跑。

读取报告的 `issues`：`failure` 必须修复后重新检查；`review` 是疑点或必须进行的人工检查，不等于确认缺陷。当前命令自动核对正文、代码、图片解码/资产对应、表格内容与合并属性、脚注指向与返回、MathML、文件结构和包内链接。PDF 图片相对于现存缓存裁图核对，缺少缓存会保留待复核项；图片裁切、原文结构和下文语义/视觉检查仍须单独完成。SVG 自动检查只覆盖 XML 结构和字节一致性。不能把剩余待复核项直接批量标记通过。

把实际复核保存为 `review.json`。从本次报告复制四个身份字段，每项结论列出问题 ID、解释、证据文件与实际 SHA-256。相同原因且由同一证据逐项覆盖的问题可以在一个 `issue_ids` 数组中处理；按类别全选不算证据。相对证据路径相对于 `review.json` 所在目录。

```json
{
  "schema_version": 1,
  "book_id": "从报告复制",
  "snapshot_sha256": "从报告复制",
  "source_sha256": "从报告 source.sha256 复制",
  "delivery_sha256": "从报告 delivery.sha256 复制",
  "decisions": [
    {
      "issue_ids": ["从 issues 复制待复核 ID"],
      "outcome": "verified",
      "note": "具体检查范围、方法和结果",
      "evidence": [{"path": "evidence.json", "sha256": "实际证据摘要"}]
    }
  ],
  "findings": []
}
```

`decisions.outcome` 可为 `verified`（有证据通过）、`false_positive`（有证据排除疑点）、`limitation`（已说明的交付限制）、`defect`（确认缺陷）。新发现但程序未列出的问题加入 `findings`，结构为 `id`、`outcome`、`note`、`evidence`；outcome 可为 `defect`、`limitation` 或 `out_of_scope`。证据应包含对应原文位置、译文或页面观察；仅保存模型自评或“已检查”不够。遗漏、误译、坏链接和未完成检查不能作为 limitation 放行。

再用同一命令增加 `--review "/absolute/path/review.json"`，将结果另存为最终报告。程序验证文件摘要和快照一致性，不自动证明人工结论正确。确认缺陷产生 `failed`；超出承诺范围产生 `outside_support`；未处理项保持 `needs_review`。全部项目有有效证据且无缺陷后才返回 `passed` 或 `passed_with_limitations`。报告中限制必须在交付说明中列出。证据文件变化、译文/术语/结构变化或重新导出后旧记录失效，重新核查受影响项并绑定新快照。

只验收任务在保存失败原因、证据、实际未验证范围和修复建议后结束。完整译书任务则按恢复手册处理范围内问题，修复后重新导出、重验；同一失败无新证据时停止重复尝试，给用户具体阻塞结论。

## 1. 原书到规范化内容

- EPUB：用原书 OPF/spine/目录核对章节顺序、首尾段落和特殊内容。目录可能与正文重复，不能按文件数量机械判断完整性。
- PDF：用原 PDF 页数、outline 和正文抽查验证解析。下面代码在项目根目录用 `.venv/bin/python` 执行，替换 book ID；它只计算来源位置覆盖，数据库以只读方式打开。

```python
import json
import sqlite3
from pathlib import Path
from pypdf import PdfReader

book_id = "当前书籍ID"
db = Path(".yushu-data/yushu.sqlite3").resolve()
with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as connection:
    source = connection.execute(
        "SELECT source_path FROM books WHERE id = ?", (book_id,)
    ).fetchone()
    if source is None:
        raise ValueError("书籍不存在")
    page_count = len(PdfReader(source[0]).pages)
    rows = connection.execute(
        "SELECT b.locator_json, b.metadata_json FROM source_blocks b "
        "JOIN sections s ON s.id = b.section_id WHERE s.book_id = ?", (book_id,)
    ).fetchall()
covered = set()
for locator_json, metadata_json in rows:
    locator, metadata = json.loads(locator_json), json.loads(metadata_json or "{}")
    indices = [locator.get("page_index")]
    indices += [fragment.get("page_index")
                for fragment in metadata.get("source_fragments", [])]
    covered.update(index for index in indices if isinstance(index, int))
print(json.dumps({
    "pdf_pages": page_count,
    "represented_pages": len(covered & set(range(page_count))),
    "unrepresented_pages_1based": [index + 1 for index in range(page_count)
                                  if index not in covered],
    "invalid_page_indices": sorted(covered - set(range(page_count))),
}, ensure_ascii=False, indent=2))
```

逐一解释未覆盖页，抽查跨页段落、复杂版面和首尾页。输出 `unrepresented_pages=[]` 只能说明每页有来源位置，不能证明每页文字或图形都完整。缺页疑点按恢复手册处理。

## 2. 当前译文与标题

通过 `GET /api/books/{book}` 取得全部章节，再逐章 `GET /api/sections/{section}`，按 `blocks[*].translatable` 筛选并检查 `translated_text` 为非空字符串。核实原文块与当前修订关联，清点未译数，不只统计所有非空指针。历史单章完成的书可以没有整书 job；应以块级证据判定内容完整。

阅读 `analysis` 风险、章节分析和块风险；检查中文书名、章节 `translated_title`、正文标题是否一致，是否存在占位标题、错位或不合理保留英文。索引、参考文献、专有名词和代码中的英文可保留，不能用“没有拉丁字母”判断译文完成。

术语检查区分正常正文与代码/公式；已确认术语的首次标注由程序校验。样章/整书期间修改术语或补入表题等源内容后，需要核实既有译文是否仍符合决定，不能只确认词表就声称全书已回写。表题是独立 caption 可译块，缺译也会阻止导出；旧结构仅有 table_caption 元数据时按恢复手册升级，不以“可译块全完成”掩盖尚未纳入翻译的文字。

## 3. 实际交付 EPUB

从下载后的候选文件重新打开，至少执行以下机械检查；文件复杂时可编写本书验证脚本保存到该书目录，复用已有报告必须先重跑。标准库 `zipfile`、项目已有的 `defusedxml.ElementTree` 足以完成结构检查；不要为读取导出文件初始化或迁移数据库。

1. **文件结构**：`ZipFile.testzip()` 返回 None；第一项 `mimetype` 未压缩且内容为 `application/epub+zip`；从 `META-INF/container.xml` 解析实际 OPF 路径；XML/XHTML 全部可解析。
2. **目录与资源**：OPF language 为 `zh-CN`，标题符合目标；manifest 路径存在，spine 引用完整；nav/NCX 顺序与规范化章节一致，中文标题无占位。解析 href/src 时按文档目录和 URL 编码处理；仅核对包内链接，外部 URL 另列范围。
3. **全块覆盖**：根据当前 `epub_export.py` 的 `_block_anchor` 和 `_block_locations` 建立原文块到 XHTML 的映射，要求所有可翻译块恰好出现且有对应译文。当前普通块锚点前缀为 `block-`，脚注为 `note-`；实际实现有变化时以代码为准。
4. **内容对应**：比较当前译文与导出正文；普通段落可做规范化空白后的文本比对。inline code、MathML、脚注 token 会转换为标签与链接，须按对应 metadata 比较语义片段或检查结构，不能把原始 token 字符串直接和 XHTML 全文比较。表格核对行列与各单元格。
5. **原样内容**：代码块逐一与原文比对；图片资源全部存在，核对每个图片块的引用及可解码性；MathML/inline code/脚注引用无遗留占位 token，目标存在，脚注有返回路径。重复使用同一资产时，块数和独立图片文件数可以不同。
6. **包内链接**：逐项解析 XHTML/目录的本地 href，确认文件及 fragment ID 存在。不要把原书外部链接不可达算作 EPUB 内部锚点损坏。

保存验收报告，记录源文件 SHA-256、book ID、实际 EPUB 路径和 SHA-256、检查时间、通过项目、失败项目及未检查项目。任何译文或元数据修复后重新导出，对最终交付副本重新算摘要并打开；不要拿旧文件的报告为新快照背书。

## 4. 语义与视觉抽查

样章必须阅读原文与译文，覆盖论证关系、否定/条件、术语，以及该书出现的代码、表格、公式或脚注。全书完成后再抽查不同位置章节、末章/附录，以及发生修复或解析风险的内容；每个已知高风险项都需要解释或复核结果。

实际打开阅读器和最终 EPUB（可用的 EPUB 阅读器或支持的本地渲染方式），查看中文换行、目录跳转、图片、代码溢出、表格及脚注来回跳转。只在 Yushu 网页查看正文不能证明另一个 EPUB 阅读器的排版；无法打开最终 EPUB 时明确标记该项未验证。

项目提供选定交付文件的只读浏览器预览：

```sh
.venv/bin/yushu preview-epub "/absolute/path/中文版.epub" \
  --duration 600 --report "/absolute/path/preview.json"
```

命令保持前台运行，输出 `url`（目录）、`first_chapter_url`、逐章入口和 `epub_sha256`。在浏览器打开实际输出的 URL，点击目录及脚注来回跳转，并查看首章、中间章、末章和风险位置。预览使用启动时读取的 EPUB 快照；修改交付文件后必须重启并核对新摘要。默认绑定本机随机端口，十分钟自动关闭，也可 Ctrl-C 停止；URL 过期时重新执行命令，不把旧链接作为长期阅读入口。

预览沿用包内 XHTML、CSS、MathML 和资源，仅改写 href/src 为包内路由，禁用脚本及外部资源；主要用于 Yushu 导出的静态 EPUB。它是浏览器滚动排版，不能代表其他 EPUB 阅读器的分页效果。`preview.json` 只证明打开的是哪个快照，不证明视觉通过。另存复核记录，写明实际页面/块位置、观察和跳转结果，并将该记录和预览摘要绑定到 `review.json`。不以 DOM 文本存在代替实际页面观察；使用其他渲染器时先验证公式、中文字体和脚注支持，公式被压成普通文本时更换验收入口。

通过条件是无已知影响交付的缺失/损坏，且规定抽查有证据。全书机械完整性不等于逐句翻译质量认证。交付说明保留实际限制，例如 PDF 输出为重排版 EPUB、图内英文不改绘、列表导出行为等，以当前项目实现为准。漏译的表题属于待修缺陷。
