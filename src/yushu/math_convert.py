from __future__ import annotations

import hashlib
import re
from typing import Any

import latex2mathml.converter as _latex2mathml
from defusedxml import ElementTree

_DISPLAY_BLOCK_RE = re.compile(r"^\s*\$\$(.+?)\$\$\s*$", re.DOTALL)
# 匹配非空行内 $...$ 公式，不跨 $$，且闭 $ 后不紧跟数字（避免把 "$10 and $20" 误配成公式）。
_INLINE_MATH_RE = re.compile(r"(?<!\\)(?<!\$)\$(?!\$|\s)(.+?)(?<!\s)(?<!\\)\$(?!\$|\d)")
_EQNO_RE = re.compile(r"\\(?:eqno|tag)\{([^{}]+)\}")
_TRAILING_TAG_RE = re.compile(r"\s*\\(?:eqno|tag)\{([^{}]+)\}\s*$")
_TRAILING_QUAD_PAREN_RE = re.compile(r"\s*\\q?quad\s*\(([0-9A-Za-z.\-]+)\)\s*$")
_ALIGNED_RE = re.compile(r"\\(begin|end)\{aligned\}(?:\[[tbc]\])?")
_CURRENCY_UNIT_RE = re.compile(r"^\d+(?:[.,]\d+)*\s*(?:million|billion|thousand|[KMBkmb])$")
_MATHML_SANITIZER_VERSION = 1


def latex_to_trusted_mathml(latex: str, *, display: str = "inline") -> dict[str, Any]:
    """将 LaTeX 转为经 XML 严格校验的 MathML 描述字典；失败时仅保留 alttext 安全回退。"""

    raw = latex.strip()
    body = raw
    equation_tag: str | None = None
    if display == "block":
        body, equation_tag = _extract_display_equation_tag(raw)
    cleaned = _prepare_latex(body)
    markup = _convert_valid_mathml(cleaned, display=display)
    result: dict[str, Any] = {
        "display": display,
        "alttext": raw,
        "fallback_text": raw,
        "sanitizer_version": _MATHML_SANITIZER_VERSION,
    }
    if equation_tag is not None:
        result["equation_tag"] = equation_tag
    if markup is not None:
        result["markup"] = markup
    return result


def annotate_latex_math_in_block(
    text: str,
    metadata: dict[str, Any],
    *,
    block_key: str,
) -> tuple[str, dict[str, Any]]:
    """识别文本中的独立 $$...$$ 或行内 $...$ 公式，写入 Yushu 原生 MathML 元数据。"""

    if "$" not in text:
        return text, metadata

    display_match = _DISPLAY_BLOCK_RE.fullmatch(text)
    if display_match is not None:
        latex = display_match.group(1).strip()
        if latex:
            mathml = latex_to_trusted_mathml(latex, display="block")
            group_id = "math-" + hashlib.sha256(f"{block_key}:{latex}".encode()).hexdigest()[:12]
            updated = dict(metadata)
            updated["verbatim"] = True
            updated["verbatim_kind"] = "mathml"
            updated["display_group"] = {
                "kind": "mathml",
                "id": group_id,
                "size": 1,
                "index": 0,
            }
            updated["mathml"] = {k: v for k, v in mathml.items() if k != "fallback_text"}
            return latex, updated

    # 段落内如果混入了 $$...$$，先视为行内公式一并保护，避免模型改写公式或导出裸 $$。
    normalised_text = re.sub(
        r"\$\$(.+?)\$\$",
        lambda m: f"${m.group(1).strip()}$",
        text,
        flags=re.DOTALL,
    )
    spans: list[dict[str, Any]] = []
    out_parts: list[str] = []
    source_parts: list[str] = []
    cursor = 0
    for match in _INLINE_MATH_RE.finditer(normalised_text):
        inner = match.group(1).strip()
        if not inner or _CURRENCY_UNIT_RE.fullmatch(inner):
            continue
        out_parts.append(normalised_text[cursor : match.start()])
        source_parts.append(normalised_text[cursor : match.start()])
        token = f"[[math:m{len(spans) + 1}]]"
        mathml = latex_to_trusted_mathml(inner, display="inline")
        spans.append({"token": token, "scope": "inline", **mathml})
        out_parts.append(token)
        source_parts.append(inner)
        cursor = match.end()

    if not spans:
        return text, metadata

    out_parts.append(normalised_text[cursor:])
    source_parts.append(normalised_text[cursor:])
    updated = dict(metadata)
    updated["inline_source_text"] = "".join(out_parts)
    updated["inline_math_spans"] = spans
    return "".join(source_parts), updated


def _format_equation_tag(inner: str) -> str:
    cleaned = inner.strip()
    if cleaned.startswith("(") and cleaned.endswith(")"):
        return cleaned
    return f"({cleaned})"


def _extract_display_equation_tag(raw: str) -> tuple[str, str | None]:
    """从独立公式中拆出单个公式编号（保留圆括号），供右侧独立对齐渲染。"""

    trailing = _TRAILING_TAG_RE.search(raw)
    if trailing is not None:
        body = raw[: trailing.start()].strip()
        if body:
            return body, _format_equation_tag(trailing.group(1))

    quad_paren = _TRAILING_QUAD_PAREN_RE.search(raw)
    if quad_paren is not None:
        body = raw[: quad_paren.start()].strip()
        if body:
            return body, _format_equation_tag(quad_paren.group(1))

    matches = list(_EQNO_RE.finditer(raw))
    if len(matches) == 1:
        only = matches[0]
        body = (raw[: only.start()] + raw[only.end() :]).strip()
        if body:
            return body, _format_equation_tag(only.group(1))

    return raw, None


def _prepare_latex(raw: str) -> str:
    cleaned = _EQNO_RE.sub(lambda m: f"\\quad {_format_equation_tag(m.group(1))}", raw)
    cleaned = _ALIGNED_RE.sub(r"\\\1{align*}", cleaned)
    return cleaned.strip()


def _convert_valid_mathml(latex: str, *, display: str) -> str | None:
    try:
        markup = str(_latex2mathml.convert(latex, display=display)).strip()
    except Exception:
        return None
    if not markup or "<script" in markup.casefold():
        return None
    try:
        root = ElementTree.fromstring(markup)
    except Exception:
        return None
    if not root.tag.endswith("}math") and root.tag != "math":
        return None
    return markup
