import DOMPurify from "dompurify";
import { Marked } from "marked";

// Everything model-written or data-derived goes through marked and then DOMPurify.
// No images (a remote URL would leak what the reader opens), no forms, no styling hooks;
// links are http(s), mailto or in-page only and always open safely.
const parser = new Marked({ gfm: true, breaks: false });

const FORBID_TAGS = ["img", "picture", "style", "form", "input", "button", "textarea", "select"];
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
    FORBID_TAGS,
    FORBID_ATTR: ["style", "srcset"],
    ALLOWED_URI_REGEXP: ALLOWED_URI,
    ADD_ATTR: ["target"],
  });
}
