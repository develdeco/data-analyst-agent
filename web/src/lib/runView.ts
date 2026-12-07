import type {
  Answer,
  AnswerStatus,
  ChartArtifact,
  QueryRecord,
  RunEvent,
  RunKind,
  RunSummary,
} from "../api/types";

export type ViewStatus = "running" | AnswerStatus | "cancelled";

export type Step =
  | { id: number; kind: "status"; stage: string; text: string }
  | { id: number; kind: "narration"; text: string }
  | { id: number; kind: "tool"; tool: string; text: string }
  | { id: number; kind: "sql"; query: QueryRecord }
  | { id: number; kind: "chart"; chart: ChartArtifact }
  | { id: number; kind: "error"; text: string };

export interface SectionView {
  index: number;
  title: string;
  markdown: string;
  chart_ids: string[];
  query_ids: string[];
}

export interface Finished {
  cost_usd: number;
  latency_ms: number;
  sql_attempts: number;
  trace_url: string | null;
}

/** Everything the screens show about one run, built from streamed events or a stored run. */
export interface RunView {
  question: string;
  kind: RunKind;
  runId: string | null;
  threadId: string | null;
  status: ViewStatus;
  stage: string;
  statusText: string;
  steps: Step[];
  queries: QueryRecord[];
  charts: ChartArtifact[];
  answer: Answer | null;
  clarification: { question: string; options: string[] } | null;
  sections: SectionView[];
  report: { id: string; title: string; markdown: string } | null;
  error: string | null;
  finished: Finished | null;
}

export function emptyView(question: string, kind: RunKind): RunView {
  return {
    question,
    kind,
    runId: null,
    threadId: null,
    status: "running",
    stage: "",
    statusText: "",
    steps: [],
    queries: [],
    charts: [],
    answer: null,
    clarification: null,
    sections: [],
    report: null,
    error: null,
    finished: null,
  };
}

function describeTool(tool: string, input: Record<string, unknown>): string {
  const pick = (k: string) => (typeof input[k] === "string" ? (input[k] as string) : "");
  switch (tool) {
    case "search_schema":
      return `Searching the semantic layer: ${pick("query")}`;
    case "search_metrics":
      return `Looking up metric definitions: ${pick("query")}`;
    case "get_table_details":
      return `Reading table ${pick("table")}`;
    case "sample_values":
      return `Sampling ${pick("table")}.${pick("column")}`;
    case "run_sql":
      return `Running SQL: ${pick("purpose")}`;
    case "make_chart":
      return `Drawing a chart: ${pick("title")}`;
    case "ask_clarification":
      return "Asking a clarifying question";
    case "submit_answer":
      return "Writing the answer";
    default:
      return tool.replace(/_/g, " ");
  }
}

let stepId = 0;
const nextId = () => ++stepId;

export function applyEvent(v: RunView, e: RunEvent): RunView {
  switch (e.type) {
    case "run_started":
      return { ...v, runId: e.run_id, threadId: e.thread_id };
    case "status": {
      const text = e.message || e.stage;
      // "thinking" repeats before every model call: it names the live state, not a step
      if (e.stage === "thinking") return { ...v, statusText: text };
      return {
        ...v,
        stage: e.stage,
        statusText: text,
        steps: [...v.steps, { id: nextId(), kind: "status", stage: e.stage, text }],
      };
    }
    case "narration":
      return { ...v, steps: [...v.steps, { id: nextId(), kind: "narration", text: e.text }] };
    case "tool_call":
      return {
        ...v,
        steps: [
          ...v.steps,
          { id: nextId(), kind: "tool", tool: e.tool, text: describeTool(e.tool, e.input) },
        ],
      };
    case "sql":
      return {
        ...v,
        queries: [...v.queries.filter((q) => q.query_id !== e.query.query_id), e.query],
        steps: [...v.steps, { id: nextId(), kind: "sql", query: e.query }],
      };
    case "chart":
      return {
        ...v,
        charts: [...v.charts.filter((c) => c.chart_id !== e.chart.chart_id), e.chart],
        steps: [...v.steps, { id: nextId(), kind: "chart", chart: e.chart }],
      };
    case "clarification":
      return { ...v, clarification: { question: e.question, options: e.options } };
    case "answer":
      return { ...v, answer: e.answer, status: e.answer.status };
    case "report_section":
      return {
        ...v,
        sections: [
          ...v.sections.filter((s) => s.index !== e.index),
          {
            index: e.index,
            title: e.title,
            markdown: e.markdown,
            chart_ids: e.chart_ids,
            query_ids: e.query_ids,
          },
        ].sort((a, b) => a.index - b.index),
      };
    case "report":
      return { ...v, report: { id: e.report_id, title: e.title, markdown: e.markdown } };
    case "error":
      return {
        ...v,
        error: e.message,
        steps: [...v.steps, { id: nextId(), kind: "error", text: e.message }],
      };
    case "run_finished":
      return {
        ...v,
        runId: e.run_id,
        status: e.status,
        finished: {
          cost_usd: e.cost_usd,
          latency_ms: e.latency_ms,
          sql_attempts: e.sql_attempts,
          trace_url: e.trace_url,
        },
      };
  }
}

export function viewFromSummary(run: RunSummary): RunView {
  const answer = run.answer;
  return {
    question: run.question,
    kind: run.kind,
    runId: run.run_id,
    threadId: run.thread_id,
    status: run.status,
    stage: "",
    statusText: "",
    steps: [],
    queries: run.queries,
    charts: run.charts,
    answer,
    clarification:
      answer?.status === "needs_clarification" && answer.clarification_question
        ? { question: answer.clarification_question, options: answer.clarification_options }
        : null,
    sections: [],
    report: null,
    error: null,
    finished:
      run.status === "running"
        ? null
        : {
            cost_usd: run.cost_usd,
            latency_ms: run.latency_ms,
            sql_attempts: run.sql_attempts,
            trace_url: run.trace_url,
          },
  };
}

export function primaryQuery(v: Pick<RunView, "answer" | "queries">): QueryRecord | null {
  const id = v.answer?.primary_query_id;
  const byId = id ? v.queries.find((q) => q.query_id === id) : undefined;
  if (byId) return byId;
  const ok = v.queries.filter((q) => q.status === "ok");
  return ok.length ? ok[ok.length - 1] : null;
}

/** The executive summary section of a report document, or "" if the document has none. */
export function executiveSummary(markdown: string): string {
  const m = /^## Executive summary\s*$/m.exec(markdown);
  if (!m) return "";
  const rest = markdown.slice(m.index + m[0].length);
  const next = /^## /m.exec(rest);
  return (next ? rest.slice(0, next.index) : rest).trim();
}
