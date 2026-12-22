from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from yushu.cli import main

from .pdf_factory import make_pdf


class CliTests(unittest.TestCase):
    def test_inspect_supports_a_text_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "example.pdf"
            path.write_bytes(make_pdf())
            output = io.StringIO()

            with patch.object(sys, "argv", ["yushu", "inspect", str(path)]):
                with redirect_stdout(output):
                    main()

        payload = json.loads(output.getvalue())
        self.assertTrue(payload["id"])
        self.assertTrue(payload["title"])
        self.assertTrue(payload["sections"])
        self.assertGreater(payload["sections"][0]["blocks_count"], 0)


if __name__ == "__main__":
    unittest.main()
