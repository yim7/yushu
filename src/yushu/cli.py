from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

from .audit import audit_book
from .audit_review import apply_review
from .config import load_env_file
from .gemini_api import GeminiClient
from .ir import (
    IrError,
    build_ir_preview_epub,
    list_pdf_backends,
    load_ir_bundle,
    parse_to_ir,
)
from .jobs import JobWorker
from .library import Library
from .llm import ModelCallError, ModelConfigurationError
from .migration import migrate_book
from .pdf import PdfError, pdf_page_count, render_pdf_pages
from .preview import serve_preview, serve_preview_bytes
from .recipe import RecipeError
from .storage import Storage, StorageError
from .structure import reparse_book
from .web import serve


def main() -> None:
    parser = _parser()
    arguments = parser.parse_args()
    data_directory = Path(arguments.data_dir).expanduser().resolve()

    if arguments.command == "migrate-book":
        try:
            report = migrate_book(
                data_directory, arguments.book_id,
                expected_source_sha256=arguments.expected_source_sha256,
                destination=Path(arguments.destination).expanduser(),
            )
        except (OSError, ValueError, sqlite3.Error, StorageError) as exc:
            parser.error(f"无法迁移结构：{exc}")
        _print_json(report)
        return

    if arguments.command == "reparse-book":
        try:
            report = reparse_book(
                data_directory, arguments.book_id,
                expected_source_sha256=arguments.expected_source_sha256,
                backup_path=Path(arguments.backup).expanduser(),
            )
        except (OSError, ValueError, sqlite3.Error, StorageError) as exc:
            parser.error(f"无法重建结构：{exc}")
        _print_json(report)
        return

    if arguments.command == "preview-epub":
        try:
            serve_preview(Path(arguments.path).expanduser().resolve(), port=arguments.port,
                          duration=arguments.duration,
                          report_path=Path(arguments.report).expanduser().resolve()
                          if arguments.report else None)
        except (OSError, ValueError, KeyError) as exc:
            parser.error(f"无法启动预览：{exc}")
        return

    if arguments.command == "preview-ir":
        try:
            ir_dir = Path(arguments.ir_dir).expanduser().resolve()
            bundle = load_ir_bundle(ir_dir)
            epub_bytes = build_ir_preview_epub(bundle)
            serve_preview_bytes(
                epub_bytes,
                ir_dir / "book.ir.json",
                port=arguments.port,
                duration=arguments.duration,
                report_path=Path(arguments.report).expanduser().resolve()
                if arguments.report else None,
            )
        except (OSError, ValueError, KeyError, IrError) as exc:
            parser.error(f"无法启动 IR 预览：{exc}")
        return

    if arguments.command == "parse":
        try:
            book, diagnostics, _ = parse_to_ir(
                Path(arguments.path).expanduser().resolve(),
                output_dir=Path(arguments.output).expanduser().resolve(),
                recipe_path=Path(arguments.recipe).expanduser().resolve()
                if arguments.recipe else None,
                pdf_backend=arguments.backend,
            )
        except (OSError, ValueError, IrError, RecipeError, PdfError) as exc:
            parser.error(f"无法解析为 Book IR：{exc}")
        _print_json(
            {
                "output": str(Path(arguments.output).expanduser().resolve()),
                "book_id": book.id,
                "title": book.title,
                "source_format": book.source_format,
                "sections_count": len(book.sections),
                "blocks_count": sum(len(section.blocks) for section in book.sections),
                "diagnostics": diagnostics,
            }
        )
        return

    if arguments.command == "render-pages":
        try:
            pages = _parse_page_spec(arguments.pages)
            rendered = render_pdf_pages(
                Path(arguments.path).expanduser().resolve(),
                pages,
                Path(arguments.output).expanduser().resolve(),
                dpi=arguments.dpi,
            )
        except (OSError, ValueError, PdfError) as exc:
            parser.error(f"无法渲染 PDF 页面：{exc}")
        _print_json({"pages": rendered})
        return

    if arguments.command == "audit-book":
        try:
            report = audit_book(
                data_directory, arguments.book_id,
                Path(arguments.epub).expanduser().resolve() if arguments.epub else None,
            )
        except (OSError, ValueError, sqlite3.Error, StorageError) as exc:
            parser.error(f"无法读取验收输入：{exc}")
        if arguments.review:
            apply_review(report, Path(arguments.review).expanduser().resolve())
        _print_json(report)
        if report["status"] in {"passed", "passed_with_limitations"}:
            return
        raise SystemExit(1 if report["status"] == "failed" else 2)

    load_env_file(Path.cwd() / ".env")
    # 常规命令仍读取 .env 中的数据目录；只读验收使用显式参数或进程环境。
    parser = _parser()
    arguments = parser.parse_args()
    data_directory = Path(arguments.data_dir).expanduser().resolve()
    if arguments.command == "serve":
        serve(data_directory, host=arguments.host, port=arguments.port)
        return
    if arguments.command == "inspect":
        path = Path(arguments.path).expanduser().resolve()
        try:
            book, diagnostics, _ = parse_to_ir(
                path,
                recipe_path=Path(arguments.recipe).expanduser().resolve()
                if arguments.recipe else None,
                pdf_backend=arguments.backend,
            )
        except (OSError, ValueError, IrError, RecipeError, PdfError) as exc:
            parser.error(f"无法检查书籍：{exc}")
        _print_json(
            {
                "id": book.id,
                "title": book.title,
                "author": book.author,
                "language": book.language,
                "source_format": book.source_format,
                "sections": [
                    {
                        "id": section.id,
                        "title": section.title,
                        "role": section.role.value,
                        "word_count": section.word_count,
                        "blocks_count": len(section.blocks),
                    }
                    for section in book.sections
                ],
                "diagnostics": diagnostics,
            }
        )
        return

    if arguments.command == "extract-pages":
        source_pdf = Path(arguments.path).expanduser().resolve()
        try:
            if arguments.pages:
                pages = _parse_page_spec(arguments.pages)
            else:
                pages = list(range(1, pdf_page_count(source_pdf) + 1))
            client = GeminiClient.from_environment()
        except (OSError, ValueError, PdfError, ModelConfigurationError) as exc:
            parser.error(f"无法提取 PDF 页面：{exc}")
        output_dir = Path(arguments.output).expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        pending_pages = [
            page
            for page in sorted(set(pages))
            if not (arguments.skip_existing and (output_dir / f"p{page:04d}.json").is_file())
        ]
        skipped = len(set(pages)) - len(pending_pages)
        workers = max(1, min(16, int(arguments.workers)))
        extracted: list[dict[str, Any]] = []
        failed_pages: list[dict[str, Any]] = []

        def process_page(item: dict[str, Any]) -> dict[str, Any]:
            page_number = int(item["page"])
            png_bytes = Path(str(item["path"])).read_bytes()
            override, call_result = client.extract_pdf_page(
                png_bytes,
                page_number=page_number,
                width_pt=float(item["width_pt"]),
                height_pt=float(item["height_pt"]),
                model=arguments.model,
            )
            target = output_dir / f"p{page_number:04d}.json"
            with tempfile.NamedTemporaryFile(dir=output_dir, delete=False) as temp_handle:
                temp_handle.write(
                    (json.dumps(override, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                )
                temp_path = Path(temp_handle.name)
            temp_path.replace(target)
            return {
                "page": page_number,
                "path": str(target),
                "blocks_count": len(override["blocks"]),
                "model": call_result.model,
                "input_tokens": call_result.input_tokens,
                "output_tokens": call_result.output_tokens,
                "duration_ms": call_result.duration_ms,
            }

        try:
            if pending_pages:
                with tempfile.TemporaryDirectory() as render_tmp:
                    rendered_pages = render_pdf_pages(
                        source_pdf,
                        pending_pages,
                        Path(render_tmp),
                        dpi=arguments.dpi,
                    )
                    if workers == 1:
                        for item in rendered_pages:
                            try:
                                extracted.append(process_page(item))
                            except (OSError, ValueError, ModelCallError) as exc:
                                failed_pages.append({"page": int(item["page"]), "error": str(exc)})
                    else:
                        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
                            futures = {
                                pool.submit(process_page, item): int(item["page"])
                                for item in rendered_pages
                            }
                            done = 0
                            total = len(futures)
                            for future in concurrent.futures.as_completed(futures):
                                page_no = futures[future]
                                done += 1
                                try:
                                    info = future.result()
                                    extracted.append(info)
                                    print(
                                        f"[extract-pages] {done}/{total} p{page_no} OK "
                                        f"({info['blocks_count']} blocks, {info['duration_ms']}ms)",
                                        file=sys.stderr,
                                        flush=True,
                                    )
                                except (OSError, ValueError, ModelCallError) as exc:
                                    failed_pages.append({"page": page_no, "error": str(exc)})
                                    print(
                                        f"[extract-pages] {done}/{total} p{page_no} FAIL: {exc}",
                                        file=sys.stderr,
                                        flush=True,
                                    )
        except (OSError, ValueError, PdfError) as exc:
            parser.error(f"视觉提取失败：{exc}")
        extracted.sort(key=lambda item: int(item["page"]))
        failed_pages.sort(key=lambda item: int(item["page"]))
        _print_json(
            {
                "skipped_existing": skipped,
                "succeeded": len(extracted),
                "failed": failed_pages,
                "pages": extracted,
            }
        )
        if failed_pages:
            raise SystemExit(1)
        return

    storage = Storage(data_directory / "yushu.sqlite3")
    storage.initialise()
    library = Library(storage, data_directory)
    if arguments.command == "import":
        result = library.import_path(Path(arguments.path).expanduser().resolve())
        _print_json(result)
    elif arguments.command == "import-ir":
        try:
            result = library.import_ir(Path(arguments.ir_dir).expanduser().resolve())
        except (OSError, ValueError, IrError, StorageError) as exc:
            parser.error(f"无法导入 Book IR：{exc}")
        _print_json(result)
    elif arguments.command == "books":
        _print_json({"books": storage.list_books()})
    elif arguments.command == "seed-translations":
        payload = json.loads(Path(arguments.json_path).read_text(encoding="utf-8"))
        translations = payload.get("translations") if isinstance(payload, dict) else payload
        if not isinstance(translations, list):
            parser.error("演示译文 JSON 必须是数组或包含 translations 数组")
        revisions = storage.add_translation_batch(
            arguments.section_id,
            translations,
            source="local-demo",
            profile_version="prototype-v0",
            require_complete=False,
        )
        _print_json({"revisions": revisions})
    elif arguments.command == "translate-section":
        try:
            client = GeminiClient.from_environment(model=arguments.model)
        except ModelConfigurationError as exc:
            parser.error(str(exc))
        job_id = storage.create_job(arguments.section_id)
        worker = JobWorker(storage, client_factory=lambda: client)
        worker.process_job(job_id)
        job = storage.get_job(job_id)
        _print_json(
            {
                "job_id": job_id,
                "status": job["status"],
                "section_id": arguments.section_id,
                "model": client.model,
                "calls": storage.list_model_calls(job_id),
                "error": job["error"],
            }
        )
        if job["status"] != "completed":
            raise SystemExit(1)
    elif arguments.command == "analyse-book":
        try:
            client = GeminiClient.from_environment(model=arguments.model)
        except ModelConfigurationError as exc:
            parser.error(str(exc))
        job_id = storage.create_book_analysis_job(arguments.book_id)
        worker = JobWorker(storage, client_factory=lambda: client)
        worker.process_job(job_id)
        job = storage.get_job(job_id)
        _print_json(
            {
                "job_id": job_id,
                "status": job["status"],
                "book_id": arguments.book_id,
                "model": client.model,
                "calls": storage.list_model_calls(job_id),
                "error": job["error"],
            }
        )
        if job["status"] != "completed":
            raise SystemExit(1)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="本地优先的双语书籍阅读器")
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("YUSHU_DATA_DIR", ".yushu-data"),
        help="本地数据库与源文件保存目录（默认 .yushu-data）",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    serve_parser = subparsers.add_parser("serve", help="启动本地 Web 阅读器")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, default=8765)

    inspect_parser = subparsers.add_parser("inspect", help="只读检查 EPUB 或文字型 PDF 及异常诊断")
    inspect_parser.add_argument("path")
    inspect_parser.add_argument("--recipe", help="可选：单书 recipe 目录或 recipe.json")
    inspect_parser.add_argument(
        "--backend",
        help=f"可选：PDF 粗解析后端（已注册：{', '.join(list_pdf_backends())}）",
    )

    parse_parser = subparsers.add_parser(
        "parse", help="将原书解析并应用单书 recipe/patches，输出可预览可 diff 的 Book IR 目录"
    )
    parse_parser.add_argument("path")
    parse_parser.add_argument("-o", "--output", required=True, help="输出 Book IR 目录")
    parse_parser.add_argument("--recipe", help="可选：单书 recipe 目录或 recipe.json")
    parse_parser.add_argument(
        "--backend",
        help=f"可选：PDF 粗解析后端（已注册：{', '.join(list_pdf_backends())}）",
    )

    render_parser = subparsers.add_parser(
        "render-pages", help="将指定 PDF 页渲染为 PNG，便于视觉检查并编写 page-overrides"
    )
    render_parser.add_argument("path")
    render_parser.add_argument("--pages", required=True, help="1-based 页码列表，如 1,20,44-46")
    render_parser.add_argument("-o", "--output", required=True, help="PNG 输出目录")
    render_parser.add_argument(
        "--dpi", type=int, default=150, help="渲染分辨率（72~300，默认 150）"
    )

    extract_parser = subparsers.add_parser(
        "extract-pages",
        help="用 Gemini 视觉 API 自动将指定（或全部）PDF 页提取为 page-overrides JSON",
    )
    extract_parser.add_argument("path")
    extract_parser.add_argument(
        "--pages", help="1-based 页码列表，如 1,20,44-46；省略时提取全部页面"
    )
    extract_parser.add_argument(
        "-o", "--output", required=True, help="page-overrides 输出目录"
    )
    extract_parser.add_argument("--model", help="可选：覆盖默认视觉模型 YUSHU_GEMINI_VISION_MODEL")
    extract_parser.add_argument(
        "--dpi", type=int, default=150, help="渲染分辨率（72~300，默认 150）"
    )
    extract_parser.add_argument(
        "--workers", type=int, default=4, help="并发视觉请求数（1~16，默认 4）"
    )
    extract_parser.add_argument(
        "--skip-existing",
        action="store_true",
        help="跳过目标目录中已存在的 pNNNN.json，便于断点续跑",
    )

    preview_ir_parser = subparsers.add_parser(
        "preview-ir", help="在翻译前以只读浏览器预览 Book IR 结构和图片"
    )
    preview_ir_parser.add_argument("ir_dir", help="包含 book.ir.json 的 Book IR 目录")
    preview_ir_parser.add_argument(
        "--port", type=int, default=0, help="默认自动选择空闲 localhost 端口"
    )
    preview_ir_parser.add_argument(
        "--duration", type=int, default=600, help="自动停止秒数，默认 600"
    )
    preview_ir_parser.add_argument("--report", help="保存预览快照、摘要和入口的 JSON 路径")

    import_parser = subparsers.add_parser("import", help="直接导入 EPUB 或文字型 PDF 到本地书架")
    import_parser.add_argument("path")

    import_ir_parser = subparsers.add_parser(
        "import-ir", help="将审定后的 Book IR 目录冻结导入本地书架"
    )
    import_ir_parser.add_argument("ir_dir", help="包含 book.ir.json 的 Book IR 目录")

    migrate_parser = subparsers.add_parser(
        "migrate-book", help="在新目录重新解析并复用可确认的译文，原书库只读"
    )
    migrate_parser.add_argument("book_id")
    migrate_parser.add_argument("--expected-source-sha256", required=True)
    migrate_parser.add_argument("--destination", required=True, help="不存在的新书库目录")

    reparse_parser = subparsers.add_parser(
        "reparse-book", help="在一致性备份后重建未翻译书籍的解析结构，不调用模型"
    )
    reparse_parser.add_argument("book_id")
    reparse_parser.add_argument("--expected-source-sha256", required=True)
    reparse_parser.add_argument(
        "--backup", required=True, help="新的 SQLite 备份路径，不覆盖已有文件"
    )

    subparsers.add_parser("books", help="列出已导入书籍")

    audit_parser = subparsers.add_parser("audit-book", help="只读验收已有译文和 EPUB，不调用模型")
    audit_parser.add_argument("book_id")
    audit_parser.add_argument("--epub", help="实际交付 EPUB；省略时只检查源文件和当前译文")
    audit_parser.add_argument("--review", help="绑定当前快照和文件摘要的人工复核 JSON")

    preview_parser = subparsers.add_parser("preview-epub", help="启动有时限的只读 EPUB 浏览器预览")
    preview_parser.add_argument("path")
    preview_parser.add_argument("--port", type=int, default=0,
                                help="默认自动选择空闲 localhost 端口")
    preview_parser.add_argument("--duration", type=int, default=600, help="自动停止秒数，默认 600")
    preview_parser.add_argument("--report", help="保存预览快照、摘要和入口的 JSON 路径")

    seed_parser = subparsers.add_parser("seed-translations", help="导入本地演示译文，不调用模型")
    seed_parser.add_argument("section_id")
    seed_parser.add_argument("json_path")

    translate_parser = subparsers.add_parser(
        "translate-section", help="用配置的模型 API 翻译一章并保存为新修订"
    )
    translate_parser.add_argument("section_id")
    translate_parser.add_argument("--model")

    analysis_parser = subparsers.add_parser(
        "analyse-book", help="用配置的模型 API 生成整书翻译前分析和待确认术语"
    )
    analysis_parser.add_argument("book_id")
    analysis_parser.add_argument("--model")
    return parser


def _parse_page_spec(spec: str) -> list[int]:
    pages: list[int] = []
    for token in spec.split(","):
        part = token.strip()
        if not part:
            continue
        if "-" in part:
            start_raw, end_raw = part.split("-", 1)
            start = int(start_raw.strip())
            end = int(end_raw.strip())
            if start < 1 or end < start:
                raise ValueError(f"无效页码区间：{part}")
            pages.extend(range(start, end + 1))
        else:
            page = int(part)
            if page < 1:
                raise ValueError(f"页码必须 >= 1：{part}")
            pages.append(page)
    if not pages:
        raise ValueError("页码列表不能为空")
    return pages


def _print_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))
