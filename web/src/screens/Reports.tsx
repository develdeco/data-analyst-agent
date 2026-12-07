import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage, streamEvents } from "../api/client";
import type { ReportListItem } from "../api/types";
import { Chart } from "../components/Chart";
import { Empty, ErrorBanner, Markdown, Spinner, StatusBadge } from "../components/basics";
import { RunMeta, Timeline } from "../components/run";
import { formatTime } from "../lib/format";
import {
  applyEvent,
  emptyView,
  executiveSummary,
  type RunView,
  type SectionView,
} from "../lib/runView";

const EXAMPLE_BRIEFS = [
  "Monthly revenue review for November 2026",
  "Customer health and churn review for the last quarter",
  "Support load and customer satisfaction review for 2026",
];

const STAGES = [
  { id: "planning", label: "Plan" },
  { id: "researching", label: "Research sections" },
  { id: "summarizing", label: "Executive summary" },
  { id: "assembling", label: "Assemble" },
];

function stageIndex(v: RunView): number {
  if (v.report || v.status !== "running") return STAGES.length;
  // sections run in parallel, so progress is the furthest phase any status has reached
  let at = 0;
  for (const s of v.steps) {
    if (s.kind !== "status") continue;
    const i = STAGES.findIndex((x) => x.id === s.stage);
    if (i > at) at = i;
  }
  return at;
}

function plannedSections(v: RunView): number | null {
  for (let i = v.steps.length - 1; i >= 0; i--) {
    const s = v.steps[i];
    if (s?.kind === "status") {
      const m = /Section \d+ of (\d+)/.exec(s.text);
      if (m) return Number(m[1]);
    }
  }
  return null;
}

export function ReportsScreen() {
  const [brief, setBrief] = useState("");
  const [view, setView] = useState<RunView | null>(null);
  const [running, setRunning] = useState(false);
  const [list, setList] = useState<ReportListItem[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [openId, setOpenId] = useState<string | null>(null);
  const abort = useRef<AbortController | null>(null);

  const refresh = useCallback(() => {
    api<ReportListItem[]>("/api/reports")
      .then((r) => {
        setList(r);
        setListError(null);
      })
      .catch((e: unknown) => setListError(errorMessage(e)));
  }, []);
  useEffect(refresh, [refresh]);

  async function generate(text: string) {
    const b = text.trim();
    if (!b || abort.current) return;
    const ac = new AbortController();
    abort.current = ac;
    setRunning(true);
    setOpenId(null);
    setView(emptyView(b, "report"));
    const patch = (fn: (v: RunView) => RunView) => setView((v) => (v ? fn(v) : v));
    try {
      await streamEvents("/api/reports", { brief: b }, (e) => patch((v) => applyEvent(v, e)), ac.signal);
      patch((v) =>
        v.status === "running"
          ? { ...v, status: "error", error: "The connection closed before the report finished." }
          : v,
      );
    } catch (e) {
      const cancelled = ac.signal.aborted;
      patch((v) => ({
        ...v,
        status: cancelled ? "cancelled" : "error",
        error: cancelled ? null : errorMessage(e),
      }));
    } finally {
      abort.current = null;
      setRunning(false);
      refresh();
    }
  }

  const shownId = openId ?? view?.report?.id ?? null;

  return (
    <main className="page reports">
      <div className="page-head">
        <h1>Reports</h1>
      </div>
      <div className="reports-layout">
        <section className="reports-main">
          <form
            className="brief-form"
            onSubmit={(e) => {
              e.preventDefault();
              void generate(brief);
            }}
          >
            <label htmlFor="brief" className="field-label">
              What should the report cover?
            </label>
            <textarea
              id="brief"
              value={brief}
              rows={3}
              maxLength={4000}
              placeholder="Describe the report you need, the period and the audience"
              onChange={(e) => setBrief(e.target.value)}
            />
            <div className="row wrap between">
              <div className="row wrap" role="group" aria-label="Example briefs">
                {EXAMPLE_BRIEFS.map((b) => (
                  <button key={b} type="button" className="chip" onClick={() => setBrief(b)}>
                    {b}
                  </button>
                ))}
              </div>
              {running ? (
                <button type="button" className="btn" onClick={() => abort.current?.abort()}>
                  Cancel
                </button>
              ) : (
                <button type="submit" className="btn btn-primary" disabled={!brief.trim()}>
                  Create report
                </button>
              )}
            </div>
          </form>

          {view && !openId && <LiveReport view={view} />}
          {openId && (
            <PastReport
              item={list?.find((r) => r.report_id === openId) ?? null}
              reportId={openId}
            />
          )}
          {!view && !openId && (
            <Empty title="No report yet">
              Write a brief above. The analyst plans the sections, researches each one with
              verified queries, and writes the summary last.
            </Empty>
          )}
          {view && !openId && shownId && (
            <DocumentFrame reportId={shownId} title={view.report?.title ?? "Report"} />
          )}
        </section>

        <aside className="reports-side" aria-label="Past reports">
          <h2>Past reports</h2>
          {listError && <ErrorBanner>{listError}</ErrorBanner>}
          {!list && !listError && <Spinner label="Loading" />}
          {list && list.length === 0 && <p className="muted">No reports for this role yet.</p>}
          <ul className="past-list">
            {list?.map((r) => (
              <li key={r.report_id}>
                <button
                  type="button"
                  className={`past-item ${openId === r.report_id ? "on" : ""}`}
                  onClick={() => setOpenId(r.report_id)}
                >
                  <span className="past-title">{r.title}</span>
                  <span className="muted small">{formatTime(r.created_at)}</span>
                </button>
              </li>
            ))}
          </ul>
          {openId && view && (
            <button type="button" className="btn btn-small btn-quiet" onClick={() => setOpenId(null)}>
              Back to the latest run
            </button>
          )}
        </aside>
      </div>
    </main>
  );
}

function ExportButtons({ reportId }: { reportId: string }) {
  return (
    <div className="row">
      <a className="btn btn-small" href={`/api/reports/${reportId}/export.md`} download>
        Export Markdown
      </a>
      <a className="btn btn-small" href={`/api/reports/${reportId}/export.html`} download>
        Export HTML
      </a>
    </div>
  );
}

/** The stored document as exported: sandboxed (no scripts, no same-origin access). */
function DocumentFrame({ reportId, title }: { reportId: string; title: string }) {
  return (
    <details className="doc-frame" open={false}>
      <summary>Document preview (as exported)</summary>
      <iframe
        title={`${title} (document preview)`}
        sandbox=""
        src={`/api/reports/${reportId}/export.html?inline=true`}
      />
    </details>
  );
}

function PastReport({ item, reportId }: { item: ReportListItem | null; reportId: string }) {
  return (
    <section className="report-live" aria-label="Report">
      <header className="report-head">
        <div>
          <h2>{item?.title ?? "Report"}</h2>
          {item && <p className="muted small">{item.brief}</p>}
        </div>
        <ExportButtons reportId={reportId} />
      </header>
      <iframe
        className="doc-open"
        title={`${item?.title ?? "Report"} (document)`}
        sandbox=""
        src={`/api/reports/${reportId}/export.html?inline=true`}
      />
    </section>
  );
}

function Progress({ view }: { view: RunView }) {
  const at = stageIndex(view);
  const total = plannedSections(view);
  return (
    <ol className="stages" aria-label="Report progress">
      {STAGES.map((s, i) => (
        <li key={s.id} className={i < at ? "done" : i === at ? "active" : ""}>
          <span className="stage-mark" aria-hidden="true" />
          {s.label}
          {s.id === "researching" && total !== null && (
            <span className="muted small">
              {" "}
              {view.sections.length} of {total} written
            </span>
          )}
        </li>
      ))}
    </ol>
  );
}

function Section({ s, view }: { s: SectionView; view: RunView }) {
  const charts = view.charts.filter((c) => s.chart_ids.includes(c.chart_id));
  return (
    <section className="report-section">
      <h3>{s.title}</h3>
      <Markdown source={s.markdown} />
      {charts.map((c) => (
        <Chart key={c.chart_id} chart={c} />
      ))}
    </section>
  );
}

function LiveReport({ view }: { view: RunView }) {
  const summary = view.report ? executiveSummary(view.report.markdown) : "";
  const failed = view.status !== "running" && !view.report;
  return (
    <section className="report-live" aria-label="Report">
      <header className="report-head">
        <div>
          <h2>{view.report?.title ?? "Report in progress"}</h2>
          {view.question !== view.report?.title && <p className="muted small">{view.question}</p>}
        </div>
        {view.report && <ExportButtons reportId={view.report.id} />}
        {!view.report && view.status !== "running" && <StatusBadge status={view.status} />}
      </header>
      {view.status === "running" && <Progress view={view} />}
      {view.status === "running" && <Timeline view={view} />}
      {view.error && <ErrorBanner title="The report failed">{view.error}</ErrorBanner>}
      {failed && view.answer && <ErrorBanner title="No report">{view.answer.answer_markdown}</ErrorBanner>}
      {view.status === "cancelled" && <div className="banner tone-muted">Cancelled.</div>}
      {view.report && (
        <div className="report-summary">
          <h3>Executive summary</h3>
          {summary ? <Markdown source={summary} /> : <p className="muted">No summary.</p>}
        </div>
      )}
      {view.sections.map((s) => (
        <Section key={s.index} s={s} view={view} />
      ))}
      {view.status === "running" && view.sections.length === 0 && (
        <p className="muted small">Sections appear here as soon as each one is verified.</p>
      )}
      {view.report && <RunMeta view={view} />}
    </section>
  );
}
