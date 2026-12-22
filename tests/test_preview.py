from __future__ import annotations

import hashlib
import http.client
import io
import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from defusedxml import ElementTree

from yushu.library import Library
from yushu.preview import EpubPreview
from yushu.storage import Storage

from .export_helpers import translate_all_sections
from .test_epub_export import _rich_epub


class PreviewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.directory = Path(self.temporary.name)
        storage = Storage(self.directory / "yushu.sqlite3")
        storage.initialise()
        library = Library(storage, self.directory)
        book = library.import_bytes(_rich_epub(), "rich.epub")
        translate_all_sections(storage, book)
        self.path = self.directory / "translated.epub"
        self.path.write_bytes(library.export_epub(book["book"]["id"]))

    def test_preserves_text_math_css_and_resources_while_mapping_links(self) -> None:
        preview = EpubPreview(self.path)
        self.addCleanup(preview.archive.close)
        route = preview.start
        member = preview.routes[route]
        original = ElementTree.fromstring(preview.archive.read(member))
        data, media_type = preview.content(route)
        rendered = ElementTree.fromstring(data)
        self.assertEqual("text/html; charset=utf-8", media_type)
        self.assertEqual(list(original.itertext()), list(rendered.itertext()))
        for before, after in zip(original.iter(), rendered.iter(), strict=True):
            self.assertEqual(before.tag, after.tag)
            for key, value in before.attrib.items():
                if key not in {"href", "src"}:
                    self.assertEqual(value, after.get(key))
                else:
                    destination = urlsplit(after.get(key))
                    result = preview.content(destination.path)
                    self.assertIsNotNone(result)
                    if key == "src":
                        source_member = preview._member(member, value)
                        self.assertEqual(preview.archive.read(source_member), result[0])
        self.assertIsNone(preview.content("/asset/../../pyproject.toml"))
        self.assertIsNone(preview.content("/asset/secret.env"))

    def test_keeps_code_that_looks_like_an_html_attribute(self) -> None:
        source = io.BytesIO()
        with (zipfile.ZipFile(self.path) as archive, zipfile.ZipFile(source, "w") as rebuilt):
            for info in archive.infolist():
                data = archive.read(info.filename)
                if info.filename == "EPUB/text/section-0001.xhtml":
                    data = data.replace(b"</main>", b'<pre>href="other.xhtml"</pre></main>')
                rebuilt.writestr(info, data)
        self.path.write_bytes(source.getvalue())
        preview = EpubPreview(self.path)
        self.addCleanup(preview.archive.close)
        self.assertIn(b'<pre>href="other.xhtml"</pre>', preview.content(preview.start)[0])

    def test_serves_fixed_snapshot_with_csp_then_stops_at_deadline(self) -> None:
        report = self.directory / "preview.json"
        original_sha = hashlib.sha256(self.path.read_bytes()).hexdigest()
        process = subprocess.Popen(  # noqa: S603 - 固定 Python 模块，仅使用本测试生成的路径
            [sys.executable, "-m", "yushu", "preview-epub", str(self.path),
             "--duration", "2", "--report", str(report)],
            cwd=self.directory, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        try:
            self.assertIsNotNone(process.stdout)
            metadata = json.loads(process.stdout.readline())
            self.path.write_bytes(b"changed after server started")
            target = urlsplit(metadata["first_chapter_url"])
            connection = http.client.HTTPConnection(target.hostname, target.port, timeout=2)
            try:
                connection.request("GET", target.path)
                response = connection.getresponse()
                body = response.read()
                self.assertEqual(200, response.status)
                self.assertIn("script-src 'none'", response.getheader("Content-Security-Policy"))
                self.assertIn(b"MathML Chapter", body)
            finally:
                connection.close()
            self.assertEqual(original_sha, json.loads(report.read_text())["epub_sha256"])
            self.assertEqual(0, process.wait(timeout=5))
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)

    def test_invalid_package_and_overwrite_attempt_are_rejected(self) -> None:
        from yushu.preview import serve_preview

        with self.assertRaisesRegex(ValueError, "不能覆盖"):
            serve_preview(self.path, report_path=self.path)
        self.path.write_bytes(b"bad zip")
        with self.assertRaisesRegex(ValueError, "ZIP"):
            EpubPreview(self.path)


if __name__ == "__main__":
    unittest.main()
