# 0045 - Report exports: charts as inline SVG (HTML) or data tables (Markdown)

Status: accepted (2026-12-07)

## Context
A report is exported as Markdown and as one HTML file that must work offline, print
well and show every chart. Charts are Vega-Lite v6 specs written by a model, with rows
from the warehouse inlined. Rendering them in the browser would need the Vega
JavaScript from a CDN (not offline) or a ~1 MB inline bundle, and would run model-chosen
spec features (expressions, URLs) in the reader's browser.

## Decision
- Add one dependency, `vl-convert-python` (pinned to 1.9.0.post1; it bundles Vega-Lite
  6.4 and a JS runtime, no Node or browser needed). The HTML export renders each chart to
  SVG offline with `vl_version="v6.4"` and inlines it. A readable default view size is
  passed as chart config; a spec's own sizing wins.
- Specs that reference external data (a `url` key outside `data.values` rows), carry
  their own nested data source (layer data, lookups) or use a data generator (`sequence`,
  `sphere`, `graticule`) are never rendered, and `allowed_base_urls=[]` is passed as well.
  Font properties and `href` channels are dropped before rendering (see ADR 0048). A chart that fails to render (or is refused)
  is replaced in the HTML by its data table and a short notice; the report still
  completes.
- The rendered SVG is sanitised before embedding: element allow-list (no script,
  foreignObject, image, style, use), `a` elements unwrapped, `on*` and `href` attributes
  and `javascript:` / remote `url()` values removed, DOCTYPE and entities refused.
- Markdown cannot embed images portably (viewers strip or block data URIs). Each chart
  appears as its title, its source query id and the data table it plots (encoded fields,
  first 20 rows).
- Everything else model-written or database-derived is hostile input: Markdown is
  rendered with raw HTML off, images off and only http(s)/mailto/# links (with
  `rel=noopener noreferrer nofollow`); titles, briefs, SQL, errors and table values are
  HTML-escaped; the Markdown export escapes raw HTML tags outside code. The HTML also
  carries a Content-Security-Policy meta tag (`default-src 'none'`, inline style only)
  and a no-referrer policy, so a sanitiser gap still cannot run script or load anything.

## Consequences
The HTML opens identically offline, prints with page-break rules, and needs no script.
Rendering costs about a second for the first chart of a process (JS runtime start); it
runs in a worker thread. A new Vega-Lite major version means bumping vl-convert and
`VEGA_LITE_VERSION` together with `charts/vegalite.py`.
