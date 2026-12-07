"""Report exports: portable Markdown and a self-contained HTML document.

Both are pure functions of a `ReportDocument`. The HTML has inline CSS, a print layout,
every chart as inline SVG and an appendix with the SQL of every query behind the numbers.
Everything model-written or database-derived is treated as hostile (ADR 0045): Markdown is
rendered with raw HTML disabled, images off and only http(s)/mailto links; every other
string is escaped; SVG goes through `sanitize_svg`; a Content-Security-Policy meta tag
blocks scripts and any network access as a second line of defense.
"""

from __future__ import annotations

import html
import re
from typing import Any

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML
from markdown_it.token import Token
from markdown_it.utils import EnvType, OptionsDict

from analyst.domain import ChartArtifact, QueryRecord
from analyst.reports.charts import ChartRenderError, chart_table, render_chart_svg
from analyst.reports.models import ReportDocument, SectionDoc

_FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_HEADING = re.compile(r"^(#{1,6})(?=\s|$)")
_CELL_MAX = 80
_LINK_OK = re.compile(r"^(?:https?://|mailto:|#)", re.I)
EXEC_SUMMARY_TITLE = "Executive summary"
APPENDIX_TITLE = "Appendix: queries"


# -- shared helpers ----------------


def demote_headings(markdown: str, by: int = 2) -> str:
    """Push model-written headings below the report's own (a section starts at level 2).
    Lines inside fenced code are left alone."""
    out: list[str] = []
    fence: str | None = None
    for line in markdown.splitlines():
        m = _FENCE.match(line)
        if m:
            mark = m.group(1)
            if fence is None:
                fence = mark[0]
            elif mark[0] == fence:
                fence = None
        elif fence is None:
            h = _HEADING.match(line)
            if h:
                line = "#" * min(6, len(h.group(1)) + by) + line[len(h.group(1)) :]
        out.append(line)
    return "\n".join(out)


_CODE_SPAN = re.compile(r"(`+[^`\n]*`+)")
_TAG_START = re.compile(r"<(?=[A-Za-z/!?])")


_LINK_DEST = re.compile(r"(\]\(\s*<?)([^)\s>]*)")
_LINK_REF = re.compile(r"^(\s{0,3}\[[^\]]*\]:\s*<?)(\S+)")


def _safe_dest(m: re.Match[str]) -> str:
    dest = html.unescape(m.group(2)).strip()
    return m.group(0) if not dest or _LINK_OK.match(dest) else m.group(1) + "#"


def _neutralize_line(part: str) -> str:
    part = _LINK_DEST.sub(_safe_dest, part)
    part = _LINK_REF.sub(_safe_dest, part)
    return _TAG_START.sub("&lt;", part)


def neutralize_html(markdown: str) -> str:
    """Escape raw HTML in model-written Markdown (outside code), so a viewer that renders
    inline HTML cannot run it. Autolinks like <https://x> lose their brackets' meaning."""
    out: list[str] = []
    fence: str | None = None
    for line in markdown.splitlines():
        m = _FENCE.match(line)
        if m:
            mark = m.group(1)
            if fence is None:
                fence = mark[0]
            elif mark[0] == fence:
                fence = None
            out.append(line)
        elif fence is not None:
            out.append(line)
        else:
            parts = _CODE_SPAN.split(line)
            out.append("".join(p if i % 2 else _neutralize_line(p) for i, p in enumerate(parts)))
    return "\n".join(out)


def _inline(text: str) -> str:
    """Plain text safe inside one line of Markdown."""
    flat = " ".join(text.split())
    flat = re.sub(r"([\\`*_\[\]<>|])", r"\\\1", flat)
    return flat


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    text = " ".join(text.split())
    if len(text) > _CELL_MAX:
        text = text[: _CELL_MAX - 1] + "..."
    text = text.replace("\\", "\\\\").replace("|", "\\|").replace("<", "&lt;")
    return text.replace("[", "\\[").replace("]", "\\]")


def _code_fence(code: str, lang: str = "") -> str:
    longest = max((len(m) for m in re.findall(r"`+", code)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{lang}\n{code.strip()}\n{fence}"


def _md_table(columns: list[str], rows: list[list[Any]]) -> str:
    head = "| " + " | ".join(_cell(c) for c in columns) + " |"
    sep = "| " + " | ".join("---" for _ in columns) + " |"
    body = ["| " + " | ".join(_cell(v) for v in r) + " |" for r in rows]
    return "\n".join([head, sep, *body])


def _chart_index(doc: ReportDocument) -> dict[str, ChartArtifact]:
    return {c.chart_id: c for c in doc.charts}


def _query_sections(doc: ReportDocument) -> dict[str, list[str]]:
    used: dict[str, list[str]] = {}
    for sec in doc.sections:
        for qid in sec.query_ids:
            used.setdefault(qid, []).append(sec.title)
    return used


def _meta_line(doc: ReportDocument) -> str:
    bits = []
    if doc.role:
        bits.append(f"Prepared for the {doc.role} role")
    if doc.data_through:
        bits.append(f"data through {doc.data_through}")
    return " - ".join(bits)


# -- Markdown ----------------


def _md_chart(chart: ChartArtifact) -> str:
    columns, rows, total = chart_table(chart)
    lines = [f"**Chart: {_inline(chart.title or chart.chart_id)}** (data from `{chart.query_id}`)"]
    if columns:
        lines += ["", _md_table(columns, rows)]
        if total > len(rows):
            lines += ["", f"_First {len(rows)} of {total} rows._"]
    return "\n".join(lines)


def _md_section(sec: SectionDoc, charts: dict[str, ChartArtifact]) -> str:
    parts = [f"## {_inline(sec.title)}", "", neutralize_html(demote_headings(sec.markdown)).strip()]
    for cid in sec.chart_ids:
        if cid in charts:
            parts += ["", _md_chart(charts[cid])]
    return "\n".join(parts)


def render_markdown(doc: ReportDocument) -> str:
    charts = _chart_index(doc)
    out: list[str] = [f"# {_inline(doc.title)}", ""]
    meta = _meta_line(doc)
    if meta:
        out += [f"_{_inline(meta)}_", ""]
    if doc.brief.strip():
        out += [
            *("> " + ln if ln else ">" for ln in neutralize_html(doc.brief.strip()).splitlines()),
            "",
        ]
    out += [
        f"## {EXEC_SUMMARY_TITLE}",
        "",
        neutralize_html(demote_headings(doc.summary_markdown)).strip(),
        "",
    ]
    for note in doc.notes:
        out += [f"_{_inline(note)}_", ""]
    for sec in doc.sections:
        out += [_md_section(sec, charts), ""]
    sections_of = _query_sections(doc)
    out += [f"## {APPENDIX_TITLE}", ""]
    if not doc.queries:
        out += ["No queries were used.", ""]
    for q in doc.queries:
        label = f"### {q.query_id}" + (f" - {_inline(q.purpose)}" if q.purpose else "")
        where = ", ".join(_inline(t) for t in sections_of.get(q.query_id, []))
        out += [label, ""]
        rows = f"{q.row_count} row" + ("" if q.row_count == 1 else "s")
        out += [rows + (f", used in: {where}" if where else ""), ""]
        out += [_code_fence(q.executed_sql or q.sql, "sql"), ""]
    return "\n".join(out).rstrip() + "\n"


# -- HTML ----------------


def _make_markdown_renderer() -> MarkdownIt:
    md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")
    md.disable("image")
    md.validateLink = lambda url: bool(_LINK_OK.match(url.strip()))

    def link_open(
        self: RendererHTML, tokens: list[Token], idx: int, options: OptionsDict, env: EnvType
    ) -> str:
        tokens[idx].attrSet("rel", "noopener noreferrer nofollow")
        return self.renderToken(tokens, idx, options, env)

    md.add_render_rule("link_open", link_open)
    return md


_MD = _make_markdown_renderer()


def markdown_to_html(markdown: str) -> str:
    return _MD.render(demote_headings(markdown))


def _esc(text: Any) -> str:
    return html.escape("" if text is None else str(text), quote=True)


def _html_table(columns: list[str], rows: list[list[Any]]) -> str:
    head = "".join(f"<th>{_esc(c)}</th>" for c in columns)
    body = "".join("<tr>" + "".join(f"<td>{_esc(v)}</td>" for v in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _html_chart(chart: ChartArtifact) -> str:
    caption = (
        f"<figcaption>{_esc(chart.title or chart.chart_id)}"
        f' <span class="src">Source: query {_esc(chart.query_id)}</span></figcaption>'
    )
    try:
        svg = render_chart_svg(chart)
    except ChartRenderError as exc:
        columns, rows, total = chart_table(chart)
        table = _html_table(columns, rows) if columns else ""
        more = (
            f"<p class='meta'>First {len(rows)} of {total} rows.</p>" if total > len(rows) else ""
        )
        return (
            f'<figure class="chart">{caption}<p class="notice">This chart could not be drawn '
            f"({_esc(exc)}). Its data is shown instead.</p>{table}{more}</figure>"
        )
    label = _esc(f"Chart: {chart.title or chart.chart_id}")
    return (
        f'<figure class="chart"><div class="svg" role="img" aria-label="{label}">{svg}</div>'
        f"{caption}</figure>"
    )


def _html_section(n: int, sec: SectionDoc, charts: dict[str, ChartArtifact]) -> str:
    figures = "".join(_html_chart(charts[c]) for c in sec.chart_ids if c in charts)
    return (
        f'<section class="report-section status-{_esc(sec.status)}" id="section-{n}">'
        f"<h2>{_esc(sec.title)}</h2>{markdown_to_html(sec.markdown)}{figures}</section>"
    )


def _html_query(q: QueryRecord, sections_of: dict[str, list[str]]) -> str:
    where = ", ".join(sections_of.get(q.query_id, []))
    rows = f"{q.row_count} row" + ("" if q.row_count == 1 else "s")
    meta = rows + (f", used in: {where}" if where else "")
    purpose = f" <span class='purpose'>{_esc(q.purpose)}</span>" if q.purpose else ""
    return (
        f'<article class="query"><h3>{_esc(q.query_id)}{purpose}</h3>'
        f'<p class="meta">{_esc(meta)}</p><pre><code>{_esc((q.executed_sql or q.sql).strip())}'
        "</code></pre></article>"
    )


def render_html(doc: ReportDocument) -> str:
    """Self-contained HTML. Blocking (renders SVG charts): call from a thread."""
    charts = _chart_index(doc)
    sections_of = _query_sections(doc)
    meta = _meta_line(doc)
    notes = "".join(f'<p class="notice">{_esc(n)}</p>' for n in doc.notes)
    parts = [
        "<!doctype html>",
        '<html lang="en"><head><meta charset="utf-8">',
        '<meta http-equiv="Content-Security-Policy" '
        "content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:\">",
        '<meta name="referrer" content="no-referrer">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        f"<title>{_esc(doc.title)}</title><style>{CSS}</style></head><body><main>",
        f"<header><h1>{_esc(doc.title)}</h1>",
        f'<p class="meta">{_esc(meta)}</p>' if meta else "",
        f'<blockquote class="brief">{_esc(doc.brief.strip())}</blockquote>'
        if doc.brief.strip()
        else "",
        "</header>",
        f'<section class="summary" id="summary"><h2>{EXEC_SUMMARY_TITLE}</h2>'
        f"{markdown_to_html(doc.summary_markdown)}{notes}</section>",
        *(_html_section(i + 1, s, charts) for i, s in enumerate(doc.sections)),
        f'<section class="appendix" id="appendix"><h2>{APPENDIX_TITLE}</h2>',
        *(_html_query(q, sections_of) for q in doc.queries),
        "" if doc.queries else "<p>No queries were used.</p>",
        "</section></main></body></html>",
    ]
    return "\n".join(p for p in parts if p)


CSS = """
:root{--ink:#1c2430;--muted:#5b6675;--line:#d9dee5;--accent:#1f5fbf;--bg:#fff;--soft:#f5f7fa}
*{box-sizing:border-box}
body{margin:0;background:var(--soft);color:var(--ink);
font:16px/1.55 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
main{max-width:56rem;margin:0 auto;padding:2.5rem 2rem;background:var(--bg)}
h1{font-size:2rem;line-height:1.2;margin:0 0 .5rem}
h2{font-size:1.4rem;margin:2.2rem 0 .75rem;padding-bottom:.3rem;border-bottom:2px solid var(--line)}
h3{font-size:1.1rem;margin:1.4rem 0 .5rem}
.meta{color:var(--muted);font-size:.9rem;margin:.25rem 0}
.brief{margin:1rem 0;padding:.6rem 1rem;border-left:4px solid var(--accent);background:var(--soft);
color:var(--muted);white-space:pre-wrap}
.notice{padding:.5rem .75rem;border:1px solid var(--line);background:var(--soft);
border-radius:4px;font-size:.92rem}
table{border-collapse:collapse;margin:1rem 0;font-size:.92rem;max-width:100%}
th,td{border:1px solid var(--line);padding:.35rem .6rem;text-align:left;vertical-align:top}
th{background:var(--soft)}
figure.chart{margin:1.5rem 0}
figure.chart .svg{overflow-x:auto}
figure.chart svg{max-width:100%;height:auto}
figcaption{font-size:.9rem;color:var(--muted);margin-top:.4rem}
.src{margin-left:.5rem;font-size:.8rem}
pre{background:var(--soft);border:1px solid var(--line);border-radius:4px;padding:.75rem;
overflow-x:auto;white-space:pre-wrap;word-break:break-word;font-size:.82rem}
code{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace}
.query .purpose{font-weight:400;color:var(--muted);font-size:.95rem}
a{color:var(--accent)}
@media print{
@page{margin:16mm}
body{background:#fff;font-size:11pt}
main{max-width:none;padding:0}
h1,h2,h3{break-after:avoid}
figure,table,pre,.query,blockquote{break-inside:avoid}
.report-section,.appendix{break-before:auto}
.appendix{break-before:page}
a{color:inherit;text-decoration:none}
}
"""
