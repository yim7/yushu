"""只读展示选定 EPUB 快照；沿用包内内容和 CSS，禁用脚本及外部资源。"""

from __future__ import annotations

import hashlib
import html
import io
import json
import mimetypes
import posixpath
import re
import threading
import zipfile
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from defusedxml import ElementTree

_OPF = "{http://www.idpf.org/2007/opf}"
_ATTRIBUTE = re.compile(r"\b(href|src)\s*=\s*([\"'])(.*?)\2", re.IGNORECASE)
_TAG = re.compile(r"<[A-Za-z][^>]*>")
_STATUS = "/__yushu_preview__/status"
_CSP = ("default-src 'self'; script-src 'none'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self' data:; object-src 'none'; "
        "frame-src 'none'; connect-src 'none'; form-action 'none'; base-uri 'none'")


class EpubPreview:
    def __init__(self, path: Path, *, data: bytes | None = None) -> None:
        self.path = path.resolve()
        raw = self.path.read_bytes() if data is None else data
        self.sha256 = hashlib.sha256(raw).hexdigest()
        try:
            self.archive = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile as exc:
            raise ValueError("不是有效的 EPUB ZIP 包") from exc
        try:
            self._load_structure()
        except Exception as exc:
            self.archive.close()
            raise ValueError(f"无法读取 EPUB 结构：{exc}") from exc

    def _load_structure(self) -> None:
        names = self.archive.namelist()
        if len(names) != len(set(names)) or self.archive.testzip() is not None:
            self.archive.close()
            raise ValueError("EPUB 包损坏或存在重名文件")
        self.names = set(names)
        self.documents = {name: f"/document/{index:04d}.html"
                          for index, name in enumerate(sorted(self.names))
                          if name.endswith((".xhtml", ".html", ".htm"))}
        self.routes = {route: name for name, route in self.documents.items()}
        container = ElementTree.fromstring(self.archive.read("META-INF/container.xml"))
        package = next(node.attrib["full-path"] for node in container.iter()
                       if node.tag.endswith("}rootfile"))
        opf = ElementTree.fromstring(self.archive.read(package))
        manifest = {item.attrib["id"]: self._member(package, item.attrib["href"])
                    for item in opf.findall(f".//{_OPF}item")}
        self.spine = [manifest[item.attrib["idref"]]
                      for item in opf.findall(f".//{_OPF}itemref")]
        if not self.spine or any(name not in self.documents for name in self.spine):
            self.archive.close()
            raise ValueError("EPUB 没有可预览的 XHTML spine")
        nav = next((self._member(package, item.attrib["href"])
                    for item in opf.findall(f".//{_OPF}item")
                    if "nav" in item.get("properties", "").split()), None)
        self.start = self.documents[self.spine[0]]
        self.navigation = self.documents.get(nav or "", self.start)

    @staticmethod
    def _member(document: str, href: str) -> str:
        return posixpath.normpath(posixpath.join(posixpath.dirname(document),
                                               unquote(urlsplit(href).path)))

    def _href(self, document: str, href: str) -> str:
        value = urlsplit(html.unescape(href))
        if value.scheme or value.netloc:
            return html.unescape(href)
        member = self._member(document, href) if value.path else document
        route = self.documents.get(member, "/asset/" + quote(member, safe="/"))
        return urlunsplit(("", "", route, value.query, value.fragment))

    def content(self, route: str) -> tuple[bytes, str] | None:
        if route in self.routes:
            member = self.routes[route]
            source = self.archive.read(member).decode("utf-8-sig")
            parsed = ElementTree.fromstring(source)
            if any(node.tag.rsplit("}", 1)[-1] == "meta"
                   and node.get("http-equiv", "").casefold() == "refresh"
                   for node in parsed.iter()):
                return None
            rendered = _TAG.sub(lambda tag: _ATTRIBUTE.sub(
                lambda match: match[1] + '="'
                + html.escape(self._href(member, match[3]), quote=True) + '"', tag[0]), source)
            return rendered.encode("utf-8"), "text/html; charset=utf-8"
        if route.startswith("/asset/"):
            member = unquote(route.removeprefix("/asset/"))
            if member in self.names and member not in self.documents:
                return self.archive.read(member), (mimetypes.guess_type(member)[0]
                                                   or "application/octet-stream")
        return None


class PreviewServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, preview: EpubPreview, port: int = 0) -> None:
        self.preview = preview
        super().__init__(("127.0.0.1", port), _PreviewHandler)
        base = f"http://127.0.0.1:{self.server_port}"
        self.metadata: dict[str, Any] = {
            "schema_version": 1, "epub_path": str(preview.path), "epub_sha256": preview.sha256,
            "started_at": datetime.now(UTC).isoformat(), "url": base + preview.navigation,
            "first_chapter_url": base + preview.start, "status_url": base + _STATUS,
            "documents": [{"member": name, "url": base + preview.documents[name]}
                          for name in preview.spine],
            "transformation": "将 href/src 映射为只读包内路由；正文、MathML、CSS 和资产沿用原包",
            "limits": ["浏览器滚动预览，不代表每一种 EPUB 阅读器的分页结果",
                       "外部资源及脚本禁用；通过视觉验收仍需查看页面并测试跳转"],
        }


class _PreviewHandler(BaseHTTPRequestHandler):
    server: PreviewServer

    def do_GET(self) -> None:  # noqa: N802 - HTTP handler protocol
        allowed = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        if self.headers.get("Host") not in allowed:
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        result: tuple[bytes, str] | None
        if path == "/":
            self.send_response(302)
            self.send_header("Location", self.server.preview.navigation)
            self.end_headers()
            return
        if path == _STATUS:
            content = json.dumps(self.server.metadata, ensure_ascii=False).encode("utf-8")
            result = content, "application/json; charset=utf-8"
        else:
            result = self.server.preview.content(path)
        if result is None:
            self.send_error(404)
            return
        body, media_type = result
        self.send_response(200)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


def serve_preview(path: Path, *, port: int = 0, duration: int = 600,
                  report_path: Path | None = None) -> None:
    if duration <= 0:
        raise ValueError("预览有效期必须大于零秒")
    if report_path is not None and report_path.resolve() == path.resolve():
        raise ValueError("预览记录不能覆盖 EPUB")
    preview = EpubPreview(path)
    _run_preview_server(preview, port=port, duration=duration, report_path=report_path)


def serve_preview_bytes(
    data: bytes,
    label_path: Path,
    *,
    port: int = 0,
    duration: int = 600,
    report_path: Path | None = None,
) -> None:
    if duration <= 0:
        raise ValueError("预览有效期必须大于零秒")
    preview = EpubPreview(label_path, data=data)
    _run_preview_server(preview, port=port, duration=duration, report_path=report_path)


def _run_preview_server(
    preview: EpubPreview,
    *,
    port: int,
    duration: int,
    report_path: Path | None,
) -> None:
    try:
        with PreviewServer(preview, port) as server:
            metadata = {**server.metadata, "duration_seconds": duration}
            if report_path is not None:
                report_path.parent.mkdir(parents=True, exist_ok=True)
                report_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2),
                                       encoding="utf-8")
            print(json.dumps(metadata, ensure_ascii=False), flush=True)
            timer = threading.Timer(duration, server.shutdown)
            timer.daemon = True
            timer.start()
            try:
                server.serve_forever(poll_interval=0.25)
            except KeyboardInterrupt:
                pass
            finally:
                timer.cancel()
    finally:
        preview.archive.close()
