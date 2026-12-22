from __future__ import annotations

import json
import logging
import mimetypes
import re
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

from .jobs import JobWorker
from .library import Library
from .revisions import revise_translations
from .storage import ConflictError, NotFoundError, Storage, StorageError

MAX_UPLOAD_BYTES = 100 * 1024 * 1024
STATIC_DIRECTORY = Path(__file__).with_name("static")
LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Response:
    status: int
    body: bytes
    content_type: str = "application/json; charset=utf-8"
    headers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def json(cls, status: int, payload: object) -> Response:
        return cls(
            status=status,
            body=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        )


class Application:
    def __init__(self, data_directory: Path) -> None:
        self.data_directory = data_directory
        self.storage = Storage(data_directory / "yushu.sqlite3")
        self.storage.initialise()
        self.library = Library(self.storage, data_directory)
        self.worker = JobWorker(self.storage)

    def start(self) -> None:
        self.worker.start()

    def close(self) -> None:
        self.worker.stop()

    def dispatch(
        self,
        method: str,
        target: str,
        *,
        headers: dict[str, str] | None = None,
        body: bytes = b"",
    ) -> Response:
        path = urlsplit(target).path
        try:
            if path.startswith("/api/"):
                return self._dispatch_api(method.upper(), path, headers or {}, body)
            return self._static(path)
        except NotFoundError as exc:
            return Response.json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except (ConflictError, StorageError) as exc:
            return Response.json(HTTPStatus.CONFLICT, {"error": str(exc)})
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            return Response.json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    def _dispatch_api(
        self, method: str, path: str, headers: dict[str, str], body: bytes
    ) -> Response:
        if method == "GET" and path == "/api/books":
            return Response.json(HTTPStatus.OK, {"books": self.storage.list_books()})
        if method == "POST" and path == "/api/books":
            media_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if media_type not in {
                "application/epub+zip",
                "application/pdf",
                "application/zip",
            }:
                return Response.json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    {
                        "error": (
                            "只接受 EPUB（application/epub+zip 或 application/zip）"
                            "或 PDF（application/pdf）"
                        )
                    },
                )
            default_filename = "upload.pdf" if media_type == "application/pdf" else "upload.epub"
            filename = Path(unquote(headers.get("x-filename", default_filename))).name
            if not body:
                raise ValueError("上传内容为空")
            if len(body) > MAX_UPLOAD_BYTES:
                raise ValueError("上传文件超过 100 MiB")
            return Response.json(HTTPStatus.CREATED, self.library.import_bytes(body, filename))

        match = re.fullmatch(r"/api/books/([a-f0-9]+)", path)
        if method == "GET" and match:
            return Response.json(HTTPStatus.OK, self.library.get_book(match.group(1)))
        if method == "PATCH" and match:
            payload = _json_body(body)
            if set(payload) != {"title", "expected_title"}:
                raise ValueError("书名修改只接受 title 和 expected_title")
            previous = _json_string(payload, "expected_title")
            book = self.storage.update_book_title(
                match.group(1), _json_string(payload, "title"), previous
            )
            return Response.json(HTTPStatus.OK, {"book": book, "previous_title": previous})

        match = re.fullmatch(r"/api/books/([a-f0-9]+)/revisions", path)
        if method == "POST" and match:
            return Response.json(HTTPStatus.OK, revise_translations(
                self.storage, match.group(1), _json_body(body),
            ))

        match = re.fullmatch(r"/api/books/([a-f0-9]+)/export\.epub", path)
        if method == "GET" and match:
            book_id = match.group(1)
            book = self.storage.get_book(book_id)
            filename = _epub_download_filename(str(book.get("title") or ""))
            return Response(
                HTTPStatus.OK,
                self.library.export_epub(book_id),
                "application/epub+zip",
                headers={
                    "Content-Disposition": _attachment_header(filename),
                    "Cache-Control": "no-store",
                },
            )

        match = re.fullmatch(r"/api/books/([a-f0-9]+)/confirm", path)
        if method == "POST" and match:
            return Response.json(
                HTTPStatus.OK, {"book": self.storage.confirm_structure(match.group(1))}
            )

        match = re.fullmatch(r"/api/books/([a-f0-9]+)/recommend", path)
        if method == "POST" and match:
            return Response.json(HTTPStatus.OK, self.library.recommend_sample(match.group(1)))

        match = re.fullmatch(r"/api/books/([a-f0-9]+)/analysis/jobs", path)
        if method == "POST" and match:
            job_id = self.storage.create_book_analysis_job(match.group(1))
            self.worker.notify()
            return Response.json(HTTPStatus.ACCEPTED, {"job": self.storage.get_job(job_id)})

        match = re.fullmatch(r"/api/books/([a-f0-9]+)/translation/jobs", path)
        if method == "POST" and match:
            job_id = self.storage.create_book_translation_job(match.group(1))
            self.worker.notify()
            return Response.json(HTTPStatus.ACCEPTED, {"job": self.storage.get_job(job_id)})

        match = re.fullmatch(r"/api/books/([a-f0-9]+)/terms", path)
        if match and method == "GET":
            return Response.json(HTTPStatus.OK, {"terms": self.storage.list_terms(match.group(1))})
        if match and method == "POST":
            payload = _json_body(body)
            term = self.storage.add_term(
                match.group(1),
                str(payload.get("source_term", "")),
                str(payload.get("target_term", "")),
                str(payload.get("note", "")),
            )
            return Response.json(HTTPStatus.CREATED, {"term": term})

        match = re.fullmatch(r"/api/books/([a-f0-9]+)/progress", path)
        if match and method == "GET":
            return Response.json(
                HTTPStatus.OK,
                {"progress": self.storage.get_reading_progress(match.group(1))},
            )
        if match and method == "PUT":
            payload = _json_body(body)
            section_id = _json_string(payload, "section_id")
            raw_block_id = payload.get("block_id")
            block_id = str(raw_block_id) if isinstance(raw_block_id, str) else None
            raw_ratio = payload.get("scroll_ratio", 0.0)
            if isinstance(raw_ratio, bool) or not isinstance(raw_ratio, (int, float)):
                raise ValueError("scroll_ratio 必须是数字")
            progress = self.storage.save_reading_progress(
                match.group(1),
                section_id,
                block_id=block_id,
                scroll_ratio=float(raw_ratio),
            )
            return Response.json(HTTPStatus.OK, {"progress": progress})

        match = re.fullmatch(r"/api/books/([a-f0-9]+)/annotations", path)
        if match and method == "GET":
            return Response.json(
                HTTPStatus.OK,
                {"annotations": self.storage.list_annotations(match.group(1))},
            )
        if match and method == "POST":
            payload = _json_body(body)
            annotation = self.storage.add_annotation(
                match.group(1),
                segments=_json_annotation_segments(payload),
                note=_json_string(payload, "note"),
            )
            return Response.json(HTTPStatus.CREATED, {"annotation": annotation})

        match = re.fullmatch(r"/api/annotations/([a-f0-9]+)", path)
        if match and method == "PATCH":
            annotation = self.storage.update_annotation(
                match.group(1), _json_string(_json_body(body), "note")
            )
            return Response.json(HTTPStatus.OK, {"annotation": annotation})
        if match and method == "DELETE":
            self.storage.delete_annotation(match.group(1))
            return Response(HTTPStatus.NO_CONTENT, b"")

        match = re.fullmatch(r"/api/term-candidates/([a-f0-9]+)", path)
        if method == "PATCH" and match:
            payload = _json_body(body)
            candidate = self.storage.update_term_candidate(
                match.group(1), _json_string(payload, "target_term")
            )
            return Response.json(HTTPStatus.OK, {"candidate": candidate})

        match = re.fullmatch(r"/api/books/([a-f0-9]+)/term-candidates/confirm", path)
        if method == "POST" and match:
            payload = _json_body(body)
            raw_candidates = payload.get("candidates")
            if not isinstance(raw_candidates, list):
                raise ValueError("candidates 必须是数组")
            candidates: list[dict[str, str]] = []
            for raw_candidate in raw_candidates:
                if not isinstance(raw_candidate, dict):
                    raise ValueError("每个术语候选必须是对象")
                candidates.append(
                    {
                        "id": _json_string(raw_candidate, "id"),
                        "target_term": _json_string(raw_candidate, "target_term"),
                    }
                )
            terms = self.storage.confirm_term_candidates(match.group(1), candidates)
            return Response.json(HTTPStatus.OK, {"terms": terms})

        match = re.fullmatch(r"/api/term-candidates/([a-f0-9]+)/confirm", path)
        if method == "POST" and match:
            payload = _json_body(body)
            term = self.storage.confirm_term_candidate(
                match.group(1),
                target_term=(
                    _json_string(payload, "target_term") if "target_term" in payload else None
                ),
            )
            return Response.json(HTTPStatus.OK, {"term": term})

        match = re.fullmatch(r"/api/sections/([a-f0-9]+)", path)
        if method == "GET" and match:
            section_id = match.group(1)
            section = self.storage.get_section(section_id)
            blocks = self.storage.get_section_blocks(section_id)
            for block in blocks:
                block["asset_url"] = (
                    f"/api/assets/{block['asset_id']}" if block.get("asset_id") else None
                )
            return Response.json(
                HTTPStatus.OK,
                {
                    "section": section,
                    "blocks": blocks,
                    "annotations": self.storage.list_section_annotations(section_id),
                },
            )

        match = re.fullmatch(r"/api/sections/([a-f0-9]+)/jobs", path)
        if method == "POST" and match:
            job_id = self.storage.create_job(match.group(1))
            self.worker.notify()
            return Response.json(HTTPStatus.ACCEPTED, {"job": self.storage.get_job(job_id)})

        match = re.fullmatch(r"/api/sections/([a-f0-9]+)/missing/jobs", path)
        if method == "POST" and match:
            job_id = self.storage.create_missing_translation_job(match.group(1))
            self.worker.notify()
            return Response.json(HTTPStatus.ACCEPTED, {"job": self.storage.get_job(job_id)})

        match = re.fullmatch(r"/api/blocks/([a-f0-9]+)/revisions", path)
        if method == "GET" and match:
            return Response.json(
                HTTPStatus.OK,
                {"revisions": self.storage.get_block_revisions(match.group(1))},
            )

        match = re.fullmatch(r"/api/assets/([a-f0-9]+)", path)
        if method == "GET" and match:
            data, media_type = self.library.read_asset(match.group(1))
            return Response(HTTPStatus.OK, data, media_type)

        match = re.fullmatch(r"/api/jobs/([a-f0-9]+)", path)
        if method == "GET" and match:
            return Response.json(HTTPStatus.OK, {"job": self.storage.get_job(match.group(1))})

        match = re.fullmatch(r"/api/jobs/([a-f0-9]+)/(pause|resume)", path)
        if method == "POST" and match:
            job = (
                self.storage.request_pause(match.group(1))
                if match.group(2) == "pause"
                else self.storage.resume_job(match.group(1))
            )
            if match.group(2) == "resume":
                self.worker.notify()
            return Response.json(HTTPStatus.OK, {"job": job})

        raise NotFoundError(f"接口不存在：{method} {path}")

    def _static(self, path: str) -> Response:
        relative = path.lstrip("/")
        if relative in {"", "reader"}:
            relative = "index.html"
        if relative.startswith("static/"):
            relative = relative.removeprefix("static/")
        if not relative or relative.startswith("/") or "\\" in relative:
            raise NotFoundError(f"页面不存在：{path}")
        root = STATIC_DIRECTORY.resolve()
        candidate = (root / relative).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise NotFoundError(f"页面不存在：{path}") from exc
        if not candidate.is_file():
            raise NotFoundError(f"静态资源不存在：{relative}")
        if candidate.suffix.lower() == ".webmanifest":
            media_type = "application/manifest+json; charset=utf-8"
        else:
            media_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
            if media_type.startswith("text/") or media_type in {
                "application/javascript",
                "text/javascript",
                "application/json",
                "image/svg+xml",
            }:
                media_type += "; charset=utf-8"
        headers: dict[str, str] = {}
        if relative.startswith("assets/"):
            headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            headers["Cache-Control"] = "no-cache"
        return Response(HTTPStatus.OK, candidate.read_bytes(), media_type, headers=headers)


class YushuRequestHandler(BaseHTTPRequestHandler):
    server: YushuHTTPServer

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self._handle()

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self._handle()

    def do_PATCH(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self._handle()

    def do_PUT(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self._handle()

    def do_DELETE(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self._handle()

    def _handle(self) -> None:
        try:
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
                if length < 0:
                    raise ValueError
            except ValueError:
                response = Response.json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "Content-Length 必须是非负整数"},
                )
            else:
                response = self._response_for_request(length)
        except Exception:
            LOGGER.exception(
                "请求处理失败：%s %s",
                self.command,
                urlsplit(self.path).path,
            )
            response = Response.json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "服务器内部错误"},
            )
        self.send_response(response.status)
        self.send_header("Content-Type", response.content_type)
        self.send_header("Content-Length", str(len(response.body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; "
            "script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
            "connect-src 'self'; object-src 'none'; frame-ancestors 'none'",
        )
        for key, value in response.headers.items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(response.body)

    def _response_for_request(self, length: int) -> Response:
        if length > MAX_UPLOAD_BYTES:
            response = Response.json(
                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                {"error": "请求内容超过 100 MiB"},
            )
        else:
            body = self.rfile.read(length) if length else b""
            response = self.server.application.dispatch(
                self.command,
                self.path,
                headers={key.casefold(): value for key, value in self.headers.items()},
                body=body,
            )
        return response

    def log_message(self, format_string: str, *args: object) -> None:
        print(f"[yushu] {self.address_string()} {format_string % args}")


class YushuHTTPServer(ThreadingHTTPServer):
    def __init__(self, address: tuple[str, int], application: Application) -> None:
        super().__init__(address, YushuRequestHandler)
        self.application = application


def serve(data_directory: Path, host: str = "127.0.0.1", port: int = 8765) -> None:
    application = Application(data_directory)
    server = YushuHTTPServer((host, port), application)
    application.start()
    print(f"译书已启动：http://{host}:{server.server_port}")
    if host not in {"127.0.0.1", "localhost", "::1"}:
        print("注意：当前服务对局域网开放，请勿映射到公网。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        application.close()


def _json_body(body: bytes) -> dict[str, Any]:
    if not body:
        return {}
    value = json.loads(body.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("请求 JSON 必须是对象")
    return value


def _json_string(payload: dict[str, Any], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str):
        raise ValueError(f"{key} 必须是字符串")
    return value


def _json_int(payload: dict[str, Any], key: str) -> int:
    value = payload.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{key} 必须是整数")
    return value


def _json_annotation_segments(payload: dict[str, Any]) -> list[dict[str, object]]:
    raw_segments = payload.get("segments")
    if raw_segments is None:
        raw_segments = [payload]
    if not isinstance(raw_segments, list):
        raise ValueError("segments 必须是数组")
    segments: list[dict[str, object]] = []
    for index, raw_segment in enumerate(raw_segments):
        if not isinstance(raw_segment, dict):
            raise ValueError(f"segments[{index}] 必须是对象")
        segments.append(
            {
                "source_block_id": _json_string(raw_segment, "source_block_id"),
                "start_offset": _json_int(raw_segment, "start_offset"),
                "end_offset": _json_int(raw_segment, "end_offset"),
                "selected_text": _json_string(raw_segment, "selected_text"),
                "translation_revision_id": _json_int(raw_segment, "translation_revision_id"),
            }
        )
    return segments


def _epub_download_filename(title: str) -> str:
    safe_title = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f]+', " ", title)
    safe_title = " ".join(safe_title.split()).strip(" .")
    if safe_title.casefold().endswith(".epub"):
        safe_title = safe_title[:-5].rstrip(" .")
    if not safe_title:
        safe_title = "translated-book"
    return f"{safe_title[:120].rstrip(' .') or 'translated-book'}.epub"


def _attachment_header(filename: str) -> str:
    encoded = quote(filename, safe="")
    return f"attachment; filename=translated-book.epub; filename*=UTF-8''{encoded}"
