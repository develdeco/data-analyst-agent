import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../api/client";
import type { Answer, ChartArtifact, FeedbackOut, QueryRecord } from "../api/types";
import { formatCost, formatDuration, formatInt } from "../lib/format";
import { primaryQuery, type RunView, type Step } from "../lib/runView";
import { Chart } from "./Chart";
import { ResultTable } from "./ResultTable";
import { ErrorBanner, Markdown, Spinner, SqlBlock, StatusBadge } from "./basics";

// -- timeline ----------------

function QueryLine({ q }: { q: QueryRecord }) {
  return (
    <div className="step-sql">
      <div className="step-sql-head">
        <span className="step-label">SQL attempt {q.attempt}</span>
        <StatusBadge status={q.status} label={q.status === "ok" ? "ok" : q.status} />
        <span className="muted">
          {q.status === "ok"
            ? `${formatInt(q.row_count)} ${q.row_count === 1 ? "row" : "rows"}${q.truncated ? "+" : ""}`
            : ""}
          {q.duration_ms ? ` in ${formatDuration(q.duration_ms)}` : ""}
        </span>
        {q.purpose && <span className="step-purpose">{q.purpose}</span>}
      </div>
      {q.error && <div className="step-error">{q.error}</div>}
      <SqlBlock sql={q.executed_sql ?? q.sql} title="Show SQL" />
    </div>
  );
}

function StepRow({ step }: { step: Step }) {
  switch (step.kind) {
    case "status":
      return (
        <li className="step step-status">
          <span className="dot" />
          {step.text || step.stage}
        </li>
      );
    case "narration":
      return <li className="step step-narration">{step.text}</li>;
    case "tool":
      return (
        <li className="step step-tool">
          <span className="dot" />
          {step.text}
        </li>
      );
    case "sql":
      return (
        <li className={`step step-sql-item status-${step.query.status}`}>
          <span className="dot" />
          <QueryLine q={step.query} />
        </li>
      );
    case "chart":
      return (
        <li className="step step-tool">
          <span className="dot" />
          Chart ready: {step.chart.title || step.chart.chart_id}
          {!step.chart.valid && " (invalid)"}
        </li>
      );
    case "error":
      return (
        <li className="step step-error-item">
          <span className="dot" />
          {step.text}
        </li>
      );
  }
}

export function Timeline({ view }: { view: RunView }) {
  const running = view.status === "running";
  const box = useRef<HTMLOListElement>(null);
  useEffect(() => {
    if (running && box.current) box.current.scrollTop = box.current.scrollHeight;
  }, [view.steps.length, running]);
  if (view.steps.length === 0 && !running) return null;
  const list = (
    <ol className={`timeline ${running ? "live" : ""}`} ref={box}>
      {view.steps.map((s) => (
        <StepRow key={s.id} step={s} />
      ))}
      {running && view.steps.length === 0 && (
        <li className="step step-status">
          <span className="dot" />
          Starting
        </li>
      )}
    </ol>
  );
  if (running) {
    return (
      <div className="timeline-wrap">
        <div className="timeline-head">
          <Spinner label={view.statusText || "Working"} />
        </div>
        {list}
      </div>
    );
  }
  return (
    <details className="timeline-wrap">
      <summary>
        Steps <span className="muted">({view.steps.length})</span>
      </summary>
      {list}
    </details>
  );
}

// -- answer ----------------

export function VerificationBadge({ answer }: { answer: Answer }) {
  const v = answer.verification;
  if (v.unverified.length > 0) {
    return (
      <div className="verify tone-warn" role="status">
        <strong>
          {v.unverified.length} {v.unverified.length === 1 ? "number" : "numbers"} could not be
          verified
        </strong>
        <span>
          not found in the query results: {v.unverified.join(", ")}. Check them against the SQL
          before using them.
        </span>
      </div>
    );
  }
  if (v.numbers_checked === 0) {
    return <div className="verify tone-muted">No figures in this answer to verify.</div>;
  }
  return (
    <div className="verify tone-good" role="status">
      <strong>All {formatInt(v.numbers_checked)} numbers verified</strong>
      <span>each one appears in a query result.</span>
    </div>
  );
}

export function RunMeta({ view }: { view: RunView }) {
  const f = view.finished;
  if (!f) return null;
  const failed = view.queries.filter((q) => q.status !== "ok").length;
  return (
    <p className="run-meta">
      {formatCost(f.cost_usd)} · {formatDuration(f.latency_ms)} · {f.sql_attempts} SQL{" "}
      {f.sql_attempts === 1 ? "attempt" : "attempts"}
      {failed > 0 ? ` (${failed} failed)` : ""}
      {f.trace_url && (
        <>
          {" · "}
          <a href={f.trace_url} target="_blank" rel="noopener noreferrer">
            trace
          </a>
        </>
      )}
    </p>
  );
}

export function Feedback({ runId }: { runId: string }) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState<FeedbackOut | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      setSaved(
        await api<FeedbackOut>(`/api/runs/${runId}/feedback`, {
          method: "POST",
          body: JSON.stringify({ verdict: "wrong", note }),
        }),
      );
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  if (saved) {
    return (
      <p className="feedback-done" role="status">
        {saved.candidate
          ? `Marked as wrong. Saved as eval candidate #${saved.candidate.candidate_id}.`
          : "Marked as wrong."}
      </p>
    );
  }
  if (!open) {
    return (
      <button type="button" className="btn btn-small btn-quiet" onClick={() => setOpen(true)}>
        Mark as wrong
      </button>
    );
  }
  return (
    <div className="feedback">
      <label htmlFor={`note-${runId}`}>What is wrong with this answer? (optional)</label>
      <textarea
        id={`note-${runId}`}
        value={note}
        onChange={(e) => setNote(e.target.value)}
        rows={2}
        maxLength={2000}
        autoFocus
      />
      {error && <ErrorBanner>{error}</ErrorBanner>}
      <div className="row">
        <button type="button" className="btn btn-primary btn-small" disabled={busy} onClick={() => void submit()}>
          {busy ? "Saving" : "Save as wrong"}
        </button>
        <button type="button" className="btn btn-small btn-quiet" onClick={() => setOpen(false)}>
          Cancel
        </button>
      </div>
    </div>
  );
}

/** Charts of an answer (or all charts of a run when the answer names none). */
export function chartsFor(view: Pick<RunView, "answer" | "charts">): ChartArtifact[] {
  const ids = view.answer?.chart_ids ?? [];
  return ids.length ? view.charts.filter((c) => ids.includes(c.chart_id)) : view.charts;
}

const STATUS_NOTE: Record<string, { title: string; tone: string }> = {
  cannot_answer: { title: "The data cannot answer this", tone: "warn" },
  refused: { title: "Request declined", tone: "bad" },
  error: { title: "The run failed", tone: "bad" },
};

export function AnswerBody({
  view,
  onClarify,
  canClarify,
  allowFeedback = true,
}: {
  view: RunView;
  onClarify?: (option: string) => void;
  canClarify?: boolean;
  allowFeedback?: boolean;
}) {
  const answer = view.answer;
  const primary = primaryQuery(view);
  const others = view.queries.filter((q) => q.query_id !== primary?.query_id);
  const charts = chartsFor(view);
  const note = STATUS_NOTE[view.status];

  if (view.status === "cancelled") {
    return <div className="banner tone-muted">Cancelled before the answer was ready.</div>;
  }
  if (!answer) {
    if (view.status === "running") return null;
    return (
      <ErrorBanner title="No answer">
        {view.error ?? "The run ended without an answer."}
      </ErrorBanner>
    );
  }

  if (answer.status === "needs_clarification") {
    const q = answer.clarification_question ?? view.clarification?.question ?? "";
    const options = answer.clarification_options.length
      ? answer.clarification_options
      : (view.clarification?.options ?? []);
    return (
      <div className="clarify">
        <p className="clarify-q">{q}</p>
        <div className="row wrap">
          {options.map((o) => (
            <button
              key={o}
              type="button"
              className="btn"
              disabled={!canClarify}
              onClick={() => onClarify?.(o)}
            >
              {o}
            </button>
          ))}
        </div>
        {!canClarify && <p className="muted small">Reply in the question box to continue.</p>}
      </div>
    );
  }

  return (
    <div className="answer">
      {note && (
        <div className={`banner tone-${note.tone}`}>
          <strong>{note.title}</strong>
        </div>
      )}
      {answer.answer_markdown && <Markdown source={answer.answer_markdown} />}
      {answer.assumptions.length > 0 && (
        <div className="assumptions">
          <h4>Assumptions</h4>
          <ul>
            {answer.assumptions.map((a, i) => (
              <li key={i}>{a}</li>
            ))}
          </ul>
        </div>
      )}
      {(answer.status === "answered" || answer.status === "cannot_answer") && (
        <VerificationBadge answer={answer} />
      )}
      {charts.map((c) => (
        <Chart key={c.chart_id} chart={c} />
      ))}
      {primary && (
        <section className="evidence">
          <SqlBlock
            sql={primary.executed_sql ?? primary.sql}
            title={primary.purpose ? `SQL: ${primary.purpose}` : "SQL"}
          />
          <ResultTable query={primary} />
        </section>
      )}
      {others.length > 0 && (
        <details className="other-queries">
          <summary>
            Other queries <span className="muted">({others.length})</span>
          </summary>
          {others.map((q) => (
            <div key={q.query_id} className="other-query">
              <QueryLine q={q} />
            </div>
          ))}
        </details>
      )}
      {allowFeedback && view.runId && view.status !== "running" && (
        <div className="answer-foot">
          <RunMeta view={view} />
          <Feedback runId={view.runId} />
        </div>
      )}
    </div>
  );
}
