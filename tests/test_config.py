from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from yushu.config import load_env_file


class EnvironmentFileTests(unittest.TestCase):
    def test_loads_setting_from_env_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            env_file = Path(temporary) / ".env"
            env_file.write_text("YUSHU_GEMINI_MODEL=gemini-3.1-pro-preview\n", encoding="utf-8")

            with patch.dict(os.environ, {}, clear=True):
                load_env_file(env_file)

                self.assertEqual("gemini-3.1-pro-preview", os.environ["YUSHU_GEMINI_MODEL"])

    def test_does_not_override_existing_environment_variables(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            env_file = Path(temporary) / ".env"
            env_file.write_text(
                "YUSHU_GEMINI_MODEL=gemini-3.5-flash\n"
                "YUSHU_GEMINI_THINKING_LEVEL=low\n",
                encoding="utf-8",
            )

            with patch.dict(
                os.environ,
                {
                    "YUSHU_GEMINI_MODEL": "gemini-3.1-pro-preview",
                    "YUSHU_GEMINI_THINKING_LEVEL": "high",
                },
                clear=True,
            ):
                load_env_file(env_file)

                self.assertEqual("gemini-3.1-pro-preview", os.environ["YUSHU_GEMINI_MODEL"])
                self.assertEqual("high", os.environ["YUSHU_GEMINI_THINKING_LEVEL"])

    def test_missing_env_file_is_a_no_op(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            missing = Path(temporary) / ".env"
            with patch.dict(os.environ, {"KEEP": "unchanged"}, clear=True):
                load_env_file(missing)

                self.assertEqual({"KEEP": "unchanged"}, dict(os.environ))


if __name__ == "__main__":
    unittest.main()
