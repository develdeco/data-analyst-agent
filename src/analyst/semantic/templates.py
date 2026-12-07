"""Metric SQL templates: `{placeholder}` substitution and the sample parameters tests use."""

from __future__ import annotations

import re
from collections.abc import Mapping

_PLACEHOLDER = re.compile(r"\{(\w+)\}")

# Representative values for every placeholder used by the layer's templates.
SAMPLE_PARAMS: dict[str, str] = {
    "as_of_date": "2026-11-30",
    "as_of_month_end": "2026-11-30",
    "month_start": "2026-11-01",
    "start_date": "2026-11-01",
    "end_date": "2026-12-01",
    "start_month": "2025-12-01",
    "end_month": "2026-11-01",
}


def placeholders(sql: str) -> set[str]:
    return set(_PLACEHOLDER.findall(sql))


def render_template(sql: str, params: Mapping[str, str] = SAMPLE_PARAMS) -> str:
    """Fill `{name}` placeholders; raises KeyError naming a placeholder without a value."""

    def fill(match: re.Match[str]) -> str:
        return str(params[match.group(1)])

    return _PLACEHOLDER.sub(fill, sql)
