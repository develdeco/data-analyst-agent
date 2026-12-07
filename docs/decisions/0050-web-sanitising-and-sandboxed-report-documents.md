# 0050 - The web app sanitises all generated text and shows exported reports in a sandbox

Status: accepted (2026-12-07)

## Context
Answers, assumptions, report sections and summaries are written by a model from warehouse
data, so they are untrusted text. The app renders them as Markdown. A stored report also
has an HTML export (see 0045) that the API serves as is.

## Decision
- Every piece of model-written or data-derived Markdown goes through `marked` and then
  DOMPurify with images, forms, styles and non-http(s)/mailto/anchor URLs removed; links
  open with `noopener noreferrer nofollow`. Table cells and SQL are rendered as React text,
  never as HTML.
- The API serves the stored `ReportRecord.html` unchanged (it is already escaped and
  sanitised by `analyst.reports.export`), with `Content-Disposition` built from the title
  (ASCII slug plus RFC 5987 `filename*`), `nosniff` and a restrictive CSP. `?inline=true`
  switches the disposition to inline for the preview.
- The app previews a stored report in an iframe with an empty `sandbox` attribute (no
  scripts, unique origin) pointing at the inline export. That is the same document the
  user downloads, so the preview cannot drift from the export.
- A freshly streamed report is rendered natively section by section as they arrive; the
  document preview is offered once it exists.

## Consequences
The preview does not follow the app's dark theme (it is a paper document). A second
sanitiser (DOMPurify) exists next to the Python exporter; they guard different sinks.
