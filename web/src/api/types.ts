// Mirrors src/analyst/events.py, src/analyst/domain.py, src/analyst/appstate/store.py,
// src/analyst/semantic/models.py and the response models in src/analyst/api/app.py.
// Keep in sync.
export type Role = "finance" | "regional_emea";

export interface Column {
  name: string;
  type: string;
}
export type Cell = string | number | boolean | null;

export type QueryStatus = "ok" | "rejected" | "error";

export interface QueryRecord {
  query_id: string;
  attempt: number;
  purpose: string;
  sql: string;
  executed_sql: string | null;
  status: QueryStatus;
  error: string | null;
  columns: Column[];
  rows: Cell[][];
  row_count: number;
  truncated: boolean;
  duration_ms: number;
  warnings: string[];
  tables: string[];
}

export interface ChartArtifact {
  chart_id: string;
  query_id: string;
  title: string;
  spec: Record<string, unknown>;
  valid: boolean;
  errors: string[];
}

export interface Verification {
  numbers_checked: number;
  unverified: string[];
}

export type AnswerStatus =
  | "answered"
  | "needs_clarification"
  | "cannot_answer"
  | "refused"
  | "error";

export interface Answer {
  status: AnswerStatus;
  answer_markdown: string;
  assumptions: string[];
  clarification_question: string | null;
  clarification_options: string[];
  primary_query_id: string | null;
  query_ids: string[];
  chart_ids: string[];
  verification: Verification;
}

export interface LLMUsage {
  model: string;
  purpose: string;
  input_tokens: number;
  output_tokens: number;
  cache_read_tokens: number;
  cache_write_tokens: number;
  cost_usd: number;
}

export type RunKind = "ask" | "report";

export interface RunSummary {
  run_id: string;
  thread_id: string;
  kind: RunKind;
  role: Role;
  question: string;
  status: AnswerStatus | "running";
  answer: Answer | null;
  queries: QueryRecord[];
  charts: ChartArtifact[];
  usage: LLMUsage[];
  sql_attempts: number;
  failed_sql_attempts: number;
  cost_usd: number;
  latency_ms: number;
  trace_id: string | null;
  trace_url: string | null;
  agent_model: string;
  classifier_model: string;
  created_at: string | null;
}

export type RunEvent =
  | { type: "run_started"; run_id: string; thread_id: string; kind: RunKind; role: string }
  | { type: "status"; stage: string; message: string }
  | { type: "narration"; text: string }
  | { type: "tool_call"; tool: string; input: Record<string, unknown> }
  | { type: "sql"; query: QueryRecord }
  | { type: "chart"; chart: ChartArtifact }
  | { type: "clarification"; question: string; options: string[] }
  | { type: "answer"; answer: Answer }
  | {
      type: "report_section";
      index: number;
      title: string;
      markdown: string;
      chart_ids: string[];
      query_ids: string[];
    }
  | { type: "report"; report_id: string; title: string; markdown: string }
  | { type: "error"; message: string }
  | {
      type: "run_finished";
      run_id: string;
      status: AnswerStatus;
      cost_usd: number;
      latency_ms: number;
      sql_attempts: number;
      trace_url: string | null;
    };

// -- API responses ----------------

export interface Session {
  user_name: string | null;
  role: Role | null;
  roles: Record<string, string>;
  /** Set when the server runs a stand-in instead of the real model (the offline demo). */
  model_notice?: string | null;
}

export interface ThreadInfo {
  thread_id: string;
  role: Role;
  user_name: string;
  title: string;
  runs: RunSummary[];
}

export interface EvalCandidate {
  candidate_id: number;
  run_id: string;
  role: Role;
  turns: string[];
  agent_sql: string | null;
  note: string;
  status: string;
  created_at: string | null;
}

export interface FeedbackOut {
  candidate: EvalCandidate | null;
}

export interface ReportListItem {
  report_id: string;
  run_id: string;
  title: string;
  brief: string;
  created_at: string | null;
}

export interface ReportDetail extends ReportListItem {
  markdown: string;
  charts: ChartArtifact[];
  queries: QueryRecord[];
}

// -- semantic layer (GET /api/semantic) ----------------

export interface ColumnDef {
  name: string;
  type: string;
  description: string;
  synonyms: string[];
  sensitive: boolean;
}

export interface TableDef {
  name: string;
  description: string;
  primary_key: string[];
  grain: string;
  columns: ColumnDef[];
}

export interface JoinDef {
  left: string;
  right: string;
  relationship: "many_to_one" | "one_to_one" | "one_to_many" | "many_to_many";
}

export interface DimensionDef {
  name: string;
  expr: string;
  description: string;
  values: string[];
  synonyms: string[];
}

export interface MetricDef {
  name: string;
  label: string;
  description: string;
  synonyms: string[];
  unit: string;
  sql: string;
  series_sql: string | null;
  dimensions: string[];
}

export interface AmbiguousTerm {
  term: string;
  candidates: string[];
  resolution: "clarify" | "default";
  default: string | null;
  note: string;
}

export interface VerifiedQuery {
  question: string;
  sql: string;
}

export interface SemanticLayer {
  version: number;
  company: { name: string; description: string };
  calendar: {
    current_date: string;
    data_complete_through: string;
    data_starts: string;
    reporting_timezone: string;
    week_starts_on: string;
    notes: string;
  };
  conventions: string[];
  tables: TableDef[];
  joins: JoinDef[];
  dimensions: DimensionDef[];
  metrics: MetricDef[];
  ambiguous_terms: AmbiguousTerm[];
  verified_queries: VerifiedQuery[];
}
