from __future__ import annotations

import re
from re import Pattern

MATCHER_VERSION = "exact-word-body-first-acronym-plural-v3"


def source_term_pattern(source_term: str) -> Pattern[str]:
    plural_suffix = (
        r"(?:s)?"
        if re.fullmatch(r"[A-Z][A-Z0-9._+-]{1,7}", source_term) is not None
        else ""
    )
    return re.compile(
        rf"(?<!\w){re.escape(source_term)}{plural_suffix}(?!\w)", re.IGNORECASE
    )


def contains_source_term(text: str, source_term: str) -> bool:
    return source_term_pattern(source_term).search(text) is not None
