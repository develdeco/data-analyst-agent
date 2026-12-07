import DOMPurify from "dompurify";
import { Marked } from "marked";

// Everything model-written or data-derived goes through marked and then DOMPurify. Both the
// answer text and the warehouse text behind it can carry instructions meant for the browser,
// so the output is an allow-list of text and table tags: no media, svg, math, forms or
// styling hooks (any of them can make the browser fetch a URL with no click). The only
// attribute that survives is a link's href, limited to http(s), mailto or in-page, and
// links always open safely.
const parser = new Marked({ gfm: true, breaks: false });

export const ALLOWED_TAGS = [
  "p", "br", "hr", "strong", "b", "em", "i", "del", "s", "code", "pre", "blockquote",
  "ul", "ol", "li", "h1", "h2", "h3", "h4", "h5", "h6", "a", "sub", "sup",
  "table", "thead", "tbody", "tfoot", "tr", "th", "td",
];
const ALLOWED_ATTR = ["href", "align", "start"];
const ALLOWED_URI = /^(?:https?:|mailto:|#)/i;

DOMPurify.addHook("afterSanitizeAttributes", (node) => {
  if (node.tagName === "A") {
    node.setAttribute("rel", "noopener noreferrer nofollow");
    node.setAttribute("target", "_blank");
  }
});

export function renderMarkdown(source: string): string {
  const html = parser.parse(source, { async: false });
  return DOMPurify.sanitize(html, {
    ALLOWED_TAGS,
    ALLOWED_ATTR,
    ALLOWED_URI_REGEXP: ALLOWED_URI,
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
  });
}
