import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorMessage, streamEvents } from "../api/client";
import type { ThreadInfo } from "../api/types";
import { Empty } from "../components/basics";
import { AnswerBody, Timeline } from "../components/run";
import { StatusBadge } from "../components/basics";
import { applyEvent, emptyView, viewFromSummary, type RunView } from "../lib/runView";
import { useSession } from "../session";

const EXAMPLES = [
  "What was MRR at the end of November 2026?",
  "How many active accounts do we have by segment?",
  "Show monthly MRR for the last 12 months as a chart",
  "Which five industries have the most active accounts?",
  "What was our revenue last month?",
];

interface Turn {
  key: number;
  view: RunView;
}

export function AskScreen() {
  const { role, userName } = useSession();
  const storageKey = `analyst.thread.${role}`;
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState("");
  const [running, setRunning] = useState(false);
  const threadId = useRef<string | null>(null);
  const abort = useRef<AbortController | null>(null);
  const nextKey = useRef(1);
  const lastTurn = useRef<HTMLElement | null>(null);

  // Restore the thread of this tab after a reload.
  useEffect(() => {
    const stored = sessionStorage.getItem(storageKey);
    if (!stored) return;
    api<ThreadInfo>(`/api/threads/${stored}`)
      .then((t) => {
        threadId.current = t.thread_id;
        setTurns(t.runs.map((r) => ({ key: nextKey.current++, view: viewFromSummary(r) })));
      })
      .catch(() => sessionStorage.removeItem(storageKey));
  }, [storageKey]);

  const update = useCallback((key: number, fn: (v: RunView) => RunView) => {
    setTurns((all) => all.map((t) => (t.key === key ? { ...t, view: fn(t.view) } : t)));
  }, []);

  const send = useCallback(
    async (text: string) => {
      const q = text.trim();
      if (!q || abort.current) return;
      const key = nextKey.current++;
      const ac = new AbortController();
      abort.current = ac;
      setRunning(true);
      setQuestion("");
      setTurns((all) => [...all, { key, view: emptyView(q, "ask") }]);
      try {
        await streamEvents(
          "/api/ask",
          { question: q, thread_id: threadId.current },
          (e) => {
            if (e.type === "run_started") {
              threadId.current = e.thread_id;
              sessionStorage.setItem(storageKey, e.thread_id);
            }
            update(key, (v) => applyEvent(v, e));
          },
          ac.signal,
        );
        update(key, (v) =>
          v.status === "running"
            ? { ...v, status: "error", error: "The connection closed before the run finished." }
            : v,
        );
      } catch (e) {
        const cancelled = ac.signal.aborted;
        update(key, (v) => ({
          ...v,
          status: cancelled ? "cancelled" : "error",
          error: cancelled ? null : errorMessage(e),
        }));
      } finally {
        abort.current = null;
        setRunning(false);
      }
    },
    [storageKey, update],
  );

  useEffect(() => {
    lastTurn.current?.scrollIntoView({ block: "start", behavior: "smooth" });
  }, [turns.length]);

  function newThread() {
    abort.current?.abort();
    threadId.current = null;
    sessionStorage.removeItem(storageKey);
    setTurns([]);
    setQuestion("");
  }

  return (
    <main className="page ask">
      <div className="page-head">
        <h1>Ask</h1>
        {turns.length > 0 && (
          <button type="button" className="btn btn-small" onClick={newThread}>
            New thread
          </button>
        )}
      </div>

      {turns.length === 0 ? (
        <section className="intro">
          <Empty title={`Hello ${userName}. What do you want to know?`}>
            Questions are answered with SQL run as your role, and every number in the answer is
            checked against the query results.
          </Empty>
          <div className="examples" role="group" aria-label="Example questions">
            {EXAMPLES.map((ex) => (
              <button key={ex} type="button" className="chip" onClick={() => void send(ex)}>
                {ex}
              </button>
            ))}
          </div>
        </section>
      ) : (
        <div className="turns">
          {turns.map((t, i) => (
            <article
              key={t.key}
              className="turn"
              ref={i === turns.length - 1 ? lastTurn : undefined}
            >
              <header className="turn-q">
                <p>{t.view.question}</p>
                {t.view.status !== "answered" && t.view.status !== "running" && (
                  <StatusBadge status={t.view.status} />
                )}
              </header>
              <Timeline view={t.view} />
              {t.view.error && t.view.status !== "cancelled" && (
                <div className="banner tone-bad" role="alert">
                  <strong>Something went wrong</strong>
                  <div>{t.view.error}</div>
                </div>
              )}
              <AnswerBody
                view={t.view}
                canClarify={i === turns.length - 1 && !running}
                onClarify={(o) => void send(o)}
              />
            </article>
          ))}
        </div>
      )}

      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          void send(question);
        }}
      >
        <label htmlFor="question" className="sr-only">
          Your question
        </label>
        <textarea
          id="question"
          value={question}
          rows={2}
          maxLength={4000}
          placeholder={turns.length ? "Ask a follow-up" : "Ask a question about the business"}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              void send(question);
            }
          }}
        />
        {running ? (
          <button type="button" className="btn" onClick={() => abort.current?.abort()}>
            Cancel
          </button>
        ) : (
          <button type="submit" className="btn btn-primary" disabled={!question.trim()}>
            Ask
          </button>
        )}
      </form>
    </main>
  );
}
