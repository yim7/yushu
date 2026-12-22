from __future__ import annotations

import os
import re
from pathlib import Path


class EnvFileError(RuntimeError):
    """本地环境变量文件无法安全解析。"""


_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def load_env_file(path: Path) -> set[str]:
    """加载一个简单的 .env 文件，且不覆盖进程中已有的环境变量。

    返回成功写入环境的变量名，不返回变量值，避免调用方意外记录密钥。
    """

    if not path.exists():
        return set()
    if not path.is_file():
        raise EnvFileError(f"环境变量路径不是文件：{path}")

    loaded: set[str] = set()
    for line_number, raw_line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise EnvFileError(f".env 第 {line_number} 行缺少等号")

        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not _KEY_PATTERN.fullmatch(key):
            raise EnvFileError(f".env 第 {line_number} 行的变量名无效")

        value = _parse_value(raw_value.strip(), line_number)
        if key not in os.environ:
            os.environ[key] = value
            loaded.add(key)
    return loaded


def _parse_value(raw_value: str, line_number: int) -> str:
    if len(raw_value) >= 2 and raw_value[0] == raw_value[-1] and raw_value[0] in {"'", '"'}:
        quote = raw_value[0]
        value = raw_value[1:-1]
        if quote == '"':
            value = value.replace(r"\n", "\n").replace(r"\r", "\r").replace(r"\t", "\t")
            value = value.replace(r'\"', '"').replace(r"\\", "\\")
        return value
    if raw_value.startswith(("'", '"')) or raw_value.endswith(("'", '"')):
        raise EnvFileError(f".env 第 {line_number} 行的引号不成对")
    return raw_value
