import type { EvalCandidate } from "../api/types";
import { CopyButton, Empty, ErrorBanner, Spinner } from "../components/basics";
import { ROLE_LABEL, candidateYaml, formatTime } from "../lib/format";

export function CandidatesPanel({
  candidates,
  error,
  onOpenRun,
}: {
  candidates: EvalCandidate[] | null;
  error: string | null;
  onOpenRun: (runId: string) => void;
}) {
  if (error) return <ErrorBanner title="Could not load eval candidates">{error}</ErrorBanner>;
  if (!candidates) return <Spinner label="Loading" />;
  if (candidates.length === 0) {
    return (
      <Empty title="No eval candidates yet">
        Mark an answer as wrong and it shows up here, ready to become an eval case.
      </Empty>
    );
  }
  return (
    <section className="candidates">
      <p className="muted">
        Each candidate copies as one case in the eval dataset format. Paste it under{" "}
        <code>cases:</code> and replace the agent's SQL with the correct gold SQL.
      </p>
      {candidates.map((c) => (
        <article key={c.candidate_id} className="candidate">
          <header className="row between wrap">
            <div className="row wrap">
              <strong>#{c.candidate_id}</strong>
              <span className="muted">
                {[ROLE_LABEL[c.role] ?? c.role, formatTime(c.created_at), c.status]
                  .filter(Boolean)
                  .join(" · ")}
              </span>
            </div>
            <div className="row">
              <button type="button" className="btn btn-small" onClick={() => onOpenRun(c.run_id)}>
                Open run
              </button>
              <CopyButton text={candidateYaml(c)} label="Copy as YAML" />
            </div>
          </header>
          <ol className="turns-list">
            {c.turns.map((t, i) => (
              <li key={i}>{t}</li>
            ))}
          </ol>
          {c.note && <p className="note">Note: {c.note}</p>}
          {c.agent_sql ? (
            <details>
              <summary>Agent SQL</summary>
              <pre tabIndex={0}>
                <code>{c.agent_sql}</code>
              </pre>
            </details>
          ) : (
            <p className="muted small">The agent ran no successful query.</p>
          )}
        </article>
      ))}
    </section>
  );
}
