import { useCallback, useEffect, useMemo, useState } from "react";
import { api, errorMessage } from "../api/client";
import type { EvalCandidate, RunKind, RunSummary, SemanticLayer } from "../api/types";
import { Empty, ErrorBanner, Spinner, SqlBlock, StatusBadge } from "../components/basics";
import { Chart } from "../components/Chart";
import { ResultTable } from "../components/ResultTable";
import { AnswerBody, Feedback, chartsFor } from "../components/run";
import {
  STATUS_LABEL,
  formatCost,
  formatDuration,
  formatInt,
  formatTime,
  ROLE_LABEL,
} from "../lib/format";
import { viewFromSummary } from "../lib/runView";
import { CandidatesPanel } from "./Candidates";
import { SemanticPanel } from "./Semantic";

type Panel = "runs" | "semantic" | "candidates";
const PANELS: { id: Panel; label: string }[] = [
  { id: "runs", label: "Run history" },
  { id: "semantic", label: "Semantic layer" },
  { id: "candidates", label: "Eval candidates" },
];

export function ReviewScreen({ active }: { active: boolean }) {
  const [panel, setPanel] = useState<Panel>("runs");
  const [runs, setRuns] = useState<RunSummary[] | null>(null);
  const [runsError, setRunsError] = useState<string | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [semantic, setSemantic] = useState<SemanticLayer | null>(null);
  const [semanticError, setSemanticError] = useState<string | null>(null);
  const [candidates, setCandidates] = useState<EvalCandidate[] | null>(null);
  const [candidatesError, setCandidatesError] = useState<string | null>(null);
  const [lookup, setLookup] = useState<{ id: string; run: RunSummary | null } | null>(null);
  const [status, setStatus] = useState("");
  const [kind, setKind] = useState<"" | RunKind>("");

  const loadRuns = useCallback(() => {
    api<RunSummary[]>("/api/runs?limit=200")
      .then((r) => {
        setRuns(r);
        setRunsError(null);
      })
      .catch((e: unknown) => setRunsError(errorMessage(e)));
  }, []);
  const loadCandidates = useCallback(() => {
    api<EvalCandidate[]>("/api/eval-candidates")
      .then((r) => {
        setCandidates(r);
        setCandidatesError(null);
      })
      .catch((e: unknown) => setCandidatesError(errorMessage(e)));
  }, []);

  // Runs and candidates change while the user works elsewhere: reload when the screen opens.
  useEffect(() => {
    if (!active) return;
    loadRuns();
    loadCandidates();
  }, [active, loadRuns, loadCandidates]);
  useEffect(() => {
    if (panel === "semantic" && !semantic && active) {
      api<SemanticLayer>("/api/semantic")
        .then(setSemantic)
        .catch((e: unknown) => setSemanticError(errorMessage(e)));
    }
  }, [panel, semantic, active]);

  // A candidate can point at a run older than the 200 listed: fetch that one by id.
  const listed = selected ? (runs?.find((r) => r.run_id === selected) ?? null) : null;
  useEffect(() => {
    if (!selected || !runs || listed || lookup?.id === selected) return;
    api<RunSummary>(`/api/runs/${selected}`)
      .then((r) => setLookup({ id: selected, run: r }))
      .catch(() => setLookup({ id: selected, run: null }));
  }, [selected, runs, listed, lookup]);
  const run = listed ?? (lookup?.id === selected ? lookup.run : null);

  return (
    <main className="page review">
      <div className="page-head">
        <h1>Review</h1>
        <div className="subtabs" role="tablist" aria-label="Review sections">
          {PANELS.map((p) => (
            <button
              key={p.id}
              type="button"
              role="tab"
              aria-selected={panel === p.id}
              className={panel === p.id ? "subtab active" : "subtab"}
              onClick={() => {
                setPanel(p.id);
                setSelected(null);
              }}
            >
              {p.label}
              {p.id === "candidates" && candidates ? ` (${candidates.length})` : ""}
            </button>
          ))}
        </div>
      </div>

      {panel === "runs" && !selected && (
        <RunsTable
          runs={runs}
          error={runsError}
          onOpen={setSelected}
          onReload={loadRuns}
          filters={{ status, kind, setStatus, setKind }}
        />
      )}
      {panel === "runs" && selected && (
        <RunDetail
          run={run}
          loading={!runs || (!listed && lookup?.id !== selected)}
          onSaved={() => {
            loadRuns();
            loadCandidates();
          }}
          onBack={() => setSelected(null)}
        />
      )}
      {panel === "semantic" && <SemanticPanel layer={semantic} error={semanticError} />}
      {panel === "candidates" && (
        <CandidatesPanel
          candidates={candidates}
          error={candidatesError}
          onOpenRun={(id) => {
            setPanel("runs");
            setSelected(id);
          }}
        />
      )}
    </main>
  );
}

// -- run history ----------------

function RunsTable({
  runs,
  error,
  onOpen,
  onReload,
  filters: { status, kind, setStatus, setKind },
}: {
  runs: RunSummary[] | null;
  error: string | null;
  onOpen: (id: string) => void;
  onReload: () => void;
  /** Held by the screen so they survive opening a run and coming back. */
  filters: {
    status: string;
    kind: "" | RunKind;
    setStatus: (s: string) => void;
    setKind: (k: "" | RunKind) => void;
  };
}) {
  const shown = useMemo(
    () => (runs ?? []).filter((r) => (!status || r.status === status) && (!kind || r.kind === kind)),
    [runs, status, kind],
  );
  return (
    <section>
      <div className="filters">
        <label>
          Status
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">All</option>
            {Object.entries(STATUS_LABEL)
              .filter(([k]) => k !== "cancelled")
              .map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
          </select>
        </label>
        <label>
          Kind
          <select value={kind} onChange={(e) => setKind(e.target.value as "" | RunKind)}>
            <option value="">All</option>
            <option value="ask">Question</option>
            <option value="report">Report</option>
          </select>
        </label>
        <button type="button" className="btn btn-small" onClick={onReload}>
          Refresh
        </button>
        {runs && (
          <span className="muted small">
            {shown.length} of {runs.length} runs
          </span>
        )}
      </div>
      {error && <ErrorBanner title="Could not load runs">{error}</ErrorBanner>}
      {!runs && !error && <Spinner label="Loading runs" />}
      {runs && shown.length === 0 && (
        <Empty title="No runs match">Ask a question or change the filters.</Empty>
      )}
      {shown.length > 0 && (
        <div className="table-scroll tall" tabIndex={0} role="region" aria-label="Run history">
          <table className="data runs">
            <thead>
              <tr>
                <th scope="col">Time</th>
                <th scope="col">Role</th>
                <th scope="col">Kind</th>
                <th scope="col">Question</th>
                <th scope="col">Status</th>
                <th scope="col" className="num">SQL attempts</th>
                <th scope="col" className="num">Failed</th>
                <th scope="col" className="num">Rows</th>
                <th scope="col" className="num">Cost</th>
                <th scope="col" className="num">Latency</th>
                <th scope="col">Trace</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => {
                const primary = r.queries.find((q) => q.query_id === r.answer?.primary_query_id);
                return (
                  <tr key={r.run_id}>
                    <td className="nowrap">{formatTime(r.created_at)}</td>
                    <td className="nowrap">{ROLE_LABEL[r.role] ?? r.role}</td>
                    <td>{r.kind === "ask" ? "Question" : "Report"}</td>
                    <td className="question-cell">
                      <button type="button" className="link" onClick={() => onOpen(r.run_id)}>
                        {r.question}
                      </button>
                    </td>
                    <td>
                      <StatusBadge status={r.status} />
                    </td>
                    <td className="num">{r.sql_attempts}</td>
                    <td className={`num ${r.failed_sql_attempts ? "warn-text" : ""}`}>
                      {r.failed_sql_attempts}
                    </td>
                    <td className="num">{primary ? formatInt(primary.row_count) : "-"}</td>
                    <td className="num">{formatCost(r.cost_usd)}</td>
                    <td className="num">{r.latency_ms ? formatDuration(r.latency_ms) : "-"}</td>
                    <td>
                      {r.trace_url ? (
                        <a href={r.trace_url} target="_blank" rel="noopener noreferrer">
                          Open
                        </a>
                      ) : (
                        <span className="muted">-</span>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// -- run detail ----------------

function RunDetail({
  run,
  loading,
  onSaved,
  onBack,
}: {
  run: RunSummary | null;
  loading: boolean;
  onSaved: () => void;
  onBack: () => void;
}) {
  if (!run) {
    return (
      <section>
        <button type="button" className="btn btn-small" onClick={onBack}>
          Back to runs
        </button>
        {loading ? <Spinner label="Loading" /> : <Empty title="Run not found" />}
      </section>
    );
  }
  const view = viewFromSummary(run);
  const shown = new Set(chartsFor(view).map((c) => c.chart_id));
  const extraCharts = run.charts.filter((c) => !shown.has(c.chart_id));
  return (
    <section className="run-detail">
      <div className="row between">
        <button type="button" className="btn btn-small" onClick={onBack}>
          Back to runs
        </button>
        <span className="muted small">{run.run_id}</span>
      </div>
      <header className="detail-head">
        <h2>{run.question}</h2>
        <div className="row wrap">
          <StatusBadge status={run.status} />
          <span className="muted">
            {[run.kind === "ask" ? "Question" : "Report", ROLE_LABEL[run.role] ?? run.role, formatTime(run.created_at)]
              .filter(Boolean)
              .join(" · ")}
          </span>
          {run.trace_url && (
            <a href={run.trace_url} target="_blank" rel="noopener noreferrer">
              Trace
            </a>
          )}
        </div>
        <dl className="facts">
          <div><dt>Cost</dt><dd>{formatCost(run.cost_usd)}</dd></div>
          <div><dt>Latency</dt><dd>{formatDuration(run.latency_ms)}</dd></div>
          <div><dt>SQL attempts</dt><dd>{run.sql_attempts}</dd></div>
          <div><dt>Failed</dt><dd>{run.failed_sql_attempts}</dd></div>
          <div><dt>Agent model</dt><dd>{run.agent_model || "-"}</dd></div>
          <div><dt>Classifier</dt><dd>{run.classifier_model || "-"}</dd></div>
        </dl>
      </header>

      <h3>Answer</h3>
      <AnswerBody view={view} allowFeedback={false} />
      {run.status !== "running" && (
        <div className="answer-foot">
          <Feedback runId={run.run_id} onSaved={onSaved} />
        </div>
      )}

      <h3>Queries ({run.queries.length})</h3>
      {run.queries.length === 0 && <p className="muted">No queries were run.</p>}
      {run.queries.map((q) => (
        <article key={q.query_id} className={`query-card status-${q.status}`}>
          <header>
            <strong>{q.query_id}</strong>
            <span className="muted">attempt {q.attempt}</span>
            <StatusBadge status={q.status} />
            <span className="muted">
              {formatInt(q.row_count)} rows{q.truncated ? " (truncated)" : ""} ·{" "}
              {formatDuration(q.duration_ms)}
            </span>
          </header>
          {q.purpose && <p className="muted">{q.purpose}</p>}
          {q.error && <div className="step-error">{q.error}</div>}
          {q.warnings.map((w, i) => (
            <div key={i} className="banner tone-warn">
              {w}
            </div>
          ))}
          <SqlBlock sql={q.executed_sql ?? q.sql} open={q.status !== "ok"} />
          {q.executed_sql && q.executed_sql !== q.sql && (
            <SqlBlock sql={q.sql} title="SQL as written by the agent" />
          )}
          {q.status === "ok" && (
            <details>
              <summary>Result</summary>
              <ResultTable query={q} />
            </details>
          )}
        </article>
      ))}

      {extraCharts.length > 0 && <h3>Other charts ({extraCharts.length})</h3>}
      {extraCharts.map((c) => (
        <Chart key={c.chart_id} chart={c} />
      ))}

      <h3>LLM calls ({run.usage.length})</h3>
      {run.usage.length === 0 ? (
        <p className="muted">No model calls were recorded.</p>
      ) : (
        <div className="table-scroll" tabIndex={0} role="region" aria-label="LLM usage">
          <table className="data">
            <thead>
              <tr>
                <th scope="col">Model</th>
                <th scope="col">Purpose</th>
                <th scope="col" className="num">Input</th>
                <th scope="col" className="num">Output</th>
                <th scope="col" className="num">Cache read</th>
                <th scope="col" className="num">Cache write</th>
                <th scope="col" className="num">Cost</th>
              </tr>
            </thead>
            <tbody>
              {run.usage.map((u, i) => (
                <tr key={i}>
                  <td>{u.model}</td>
                  <td>{u.purpose}</td>
                  <td className="num">{formatInt(u.input_tokens)}</td>
                  <td className="num">{formatInt(u.output_tokens)}</td>
                  <td className="num">{formatInt(u.cache_read_tokens)}</td>
                  <td className="num">{formatInt(u.cache_write_tokens)}</td>
                  <td className="num">{formatCost(u.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
