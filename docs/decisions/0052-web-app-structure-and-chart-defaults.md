# 0052 - Web app structure and chart defaults

Status: accepted (2026-12-07)

## Context
The three screens share long-running streams: a question or report must keep running while
the user looks at Review, and switching role must not leak data across roles.

## Decision
- No router dependency: the active screen comes from the URL hash, and all three screens
  stay mounted (inactive ones `hidden`), so streams and results survive tab switches.
  Everything below the header is keyed by role: switching role remounts it and starts
  fresh threads. The thread id of the Ask screen is kept per role in `sessionStorage`
  and reloaded from `GET /api/threads/{id}`.
- Streamed events fold into one `RunView`; a stored `RunSummary` converts to the same
  view, so a live answer and a historical one use one component.
- Charts: `build_chart` adds data-driven defaults (missing field types, number and date
  axis formats, rotated crowded labels, a tooltip over the encoded fields, label overlap
  and bar width) and never overrides what the agent set. Size and colour are applied
  where the chart is drawn: the web app makes the width follow the container and themes
  it from the page's CSS variables; the HTML export keeps its fixed sizes. The same
  spec renders in both.
- `vega-embed` is loaded on demand so the first screen stays small.

## Consequences
Hidden screens still hold their state in memory; the Review screen reloads its lists when
it becomes active. A chart drawn while hidden resizes through a `ResizeObserver`.
