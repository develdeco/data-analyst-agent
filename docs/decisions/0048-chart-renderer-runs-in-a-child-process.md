# 0048 - The chart renderer runs in a child process

Status: accepted (2026-12-07)

## Context
vl-convert is a Rust and JS runtime run inside the process. A font property containing
`<` (from the model, or from warehouse data through an `{expr}`) makes it panic in code
that cannot unwind, which aborts the whole API worker and every run in flight on it. A
spec can also generate unbounded marks, so time and output size have no natural limit.
`try/except` cannot catch any of this.

## Decision
- `render_chart_svg` sends the spec to one long-lived child process
  (`analyst.reports._render_child`, one JSON request and reply per line). A crash, a
  timeout (60 s, enforced by killing the child) or an oversized SVG (2 MB) only costs that
  chart: the export falls back to its data table, and the next render starts a fresh
  child. Starting vl-convert takes seconds, so one child is reused, with requests
  serialised.
- Second layer: font properties (any key ending in `font`) and `href` channels are removed
  before rendering. The notice in the document is generic; details go to the log.

## Consequences
Rendering is serialised per process, which is fine for the volume of exports. A
`python -m` child is spawned lazily and killed at interpreter exit.
