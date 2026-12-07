import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { renderMarkdown } from "../lib/markdown";
import { STATUS_LABEL } from "../lib/format";

/** Model-written or data-derived Markdown, sanitised. */
export function Markdown({ source, className = "" }: { source: string; className?: string }) {
  const html = useMemo(() => renderMarkdown(source), [source]);
  return <div className={`md ${className}`} dangerouslySetInnerHTML={{ __html: html }} />;
}

const TONE: Record<string, string> = {
  running: "info",
  answered: "good",
  needs_clarification: "warn",
  cannot_answer: "warn",
  refused: "bad",
  error: "bad",
  cancelled: "muted",
  ok: "good",
  rejected: "warn",
};

export function StatusBadge({ status, label }: { status: string; label?: string }) {
  return (
    <span className={`badge tone-${TONE[status] ?? "muted"}`}>
      {label ?? STATUS_LABEL[status] ?? status}
    </span>
  );
}

export function ErrorBanner({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <div className="banner tone-bad" role="alert">
      {title && <strong>{title}</strong>}
      <div>{children}</div>
    </div>
  );
}

export function CopyButton({ text, label = "Copy" }: { text: string; label?: string }) {
  const [done, setDone] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return (
    <button
      type="button"
      className="btn btn-small"
      onClick={() => {
        void navigator.clipboard.writeText(text).then(() => {
          setDone(true);
          window.clearTimeout(timer.current);
          timer.current = window.setTimeout(() => setDone(false), 1500);
        });
      }}
    >
      {done ? "Copied" : label}
    </button>
  );
}

export function SqlBlock({
  sql,
  title = "SQL",
  open = false,
}: {
  sql: string;
  title?: string;
  open?: boolean;
}) {
  return (
    <details className="sql" open={open}>
      <summary>{title}</summary>
      <div className="sql-body">
        <div className="sql-actions">
          <CopyButton text={sql} label="Copy SQL" />
        </div>
        <pre tabIndex={0}>
          <code>{sql}</code>
        </pre>
      </div>
    </details>
  );
}

export function useColorScheme(): "light" | "dark" {
  const query = "(prefers-color-scheme: dark)";
  const [dark, setDark] = useState(() => window.matchMedia(query).matches);
  useEffect(() => {
    const mq = window.matchMedia(query);
    const on = () => setDark(mq.matches);
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return dark ? "dark" : "light";
}

export function Spinner({ label }: { label?: string }) {
  return (
    <span className="spinner-wrap" role="status">
      <span className="spinner" aria-hidden="true" />
      {label && <span>{label}</span>}
    </span>
  );
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <strong>{title}</strong>
      {children && <p>{children}</p>}
    </div>
  );
}
