# 0053 - The web app loads nothing remote and cannot show data under a stale role

Status: accepted (2026-12-07)

## Context
Answer text, report sections and chart specs are model-written, and the model reads
warehouse text (account names, owners) that can carry injected instructions. A browser that
fetches a URL named by that content leaks query results with no click: media tags
(`video`, `audio`, `source`, svg `image`, `table background`) in Markdown, and chart specs
with a nested `data.url`, an `image` mark or an `href` channel. Separately, the role lives in
a cookie shared by all tabs, so a tab could keep showing one role while the API answered as
another.

## Decision
- Markdown is an allow-list of text and table tags with only `href`, `align` and `start`
  attributes (`web/src/lib/markdown.ts`), not a deny-list.
- `build_chart` drops `data` at every level of the spec and marks the chart invalid when it
  names a `url`, an `href` channel or an image mark. The chart component also gives
  vega-embed a loader whose `sanitize` rejects every URL.
- The SPA is served with a Content-Security-Policy: own scripts, data and `data:` images
  only (`'unsafe-eval'` stays because Vega compiles expressions with `Function`).
- The web client sends `X-Expected-Role` with every request; a mismatch with the session
  cookie is a 409 and the app re-reads the session (also on window focus). Screens abort
  their run when they unmount, so a role switch or logout cancels the run.
- Date-only values are drawn in UTC (`utcyearmonth` for monthly series, a UTC scale
  otherwise), so a month-end point sits under its own month in every time zone.

## Consequences
Charts cannot use remote data or images, by design. The CSP would need a nonce or
`vega-interpreter` to drop `'unsafe-eval'`. Clients that do not send the header are served
under the cookie's role without the check.
