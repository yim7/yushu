# Yushu 架构边界与统一术语

## 统一术语

- **Stable Core（稳定内核）**：`src/yushu/` 中负责翻译账本、术语首次标注契约、分块检查点、定向修订、双语 Web 阅读器、EPUB 3 导出与只读验收的固定程序。
- **Book IR（规范化中间稿）**：由 `yushu parse` 产出的落盘目录（`book.ir.json` + `source.<ext>` + 可选 `assets/`、`theme.css`、`diagnostics.json`）。所有 EPUB、内置 PDF 粗解析与外部 PDF 后端都统一收敛到这一格式；结构审定后由 `yushu import-ir` 冻结入库。
- **Book Recipe（单书定制目录）**：只作用于单本书的配置目录（`recipe.json`、`patches.json`、`page-overrides/pNNN.json`、`transform.py`、`theme.css`），与核心源码彻底隔离。
- **Page Override（PDF 单页视觉覆写）**：`page-overrides/pNNN.json`（1-based 页码），用于替代 PDF 几何粗解析对疑难页（章首大图、首字母大 Logo、复杂双栏/表格/公式）的抽取结果。
- **IR Patch（声明式修补）**：`patches.json` 中的确定性操作列表，处理全书极少数孤例（如合并误拆块、修标题、删装饰块）。

## 硬性架构边界

1. **不为单本书的排版怪癖修改 `src/yushu/epub.py` 或 `src/yushu/pdf.py`。**
   - `epub.py` 只保留标准 HTML/EPUB 语义和通过 `EpubParseOptions` 注入的通用规则（`code_classes`、`heading_classes`、`caption_classes`、`ignore_classes`、`drop_cap_classes`）。
   - `pdf.py` 定位为通用文字型 PDF 粗解析器；复杂双栏、首字大 Logo、艺术字标题、矢量表格与公式页一律通过 `extract-pages` / `render-pages` + `page-overrides` 或可插拔 PDF 后端（`yushu.ir.register_pdf_backend`）处理。
2. **模型调用统一走原生 Gemini REST API（`src/yushu/gemini_api.py`）**：零外部 SDK 依赖，严格 `responseJsonSchema`，覆盖翻译、整书分析与 PDF 视觉提取。
3. **先定稿 Book IR，再入库翻译。** 在调用模型花 token 前，先用 `yushu parse` 和 `yushu preview-ir` 迭代单书 Recipe 直到章节、代码块、图片和首字还原完全干净。
4. **跨书沉淀走预设。** 只有同一排版模式在多本书反复出现时，才沉淀进 `presets/`；单书特例留在单书目录。
5. **验收与修改命令：**
   - 单测：`.venv/bin/python -m unittest discover -s tests -t .`
   - 类型检查：`.venv/bin/mypy src/yushu`
   - Lint：`.venv/bin/ruff check src/yushu tests/`
