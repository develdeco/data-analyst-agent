// Mirrors src/analyst/events.py and src/analyst/domain.py. Keep in sync.
export type Role = "finance" | "regional_emea";

export interface Column { name: string; type: string }
export type Cell = string | number | boolean | null;

export interface QueryRecord {
  query_id: string;
  attempt: number;
  purpose: string;
  sql: string;
  executed_sql: string | null;
  status: "ok" | "rejected" | "error";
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

export interface Verification { numbers_checked: number; unverified: string[] }

export type AnswerStatus = "answered" | "needs_clarification" | "cannot_answer" | "refused" | "error";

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

export type RunEvent =
  | { type: "run_started"; run_id: string; thread_id: string; kind: "ask" | "report"; role: string }
  | { type: "status"; stage: string; message: string }
  | { type: "narration"; text: string }
  | { type: "tool_call"; tool: string; input: Record<string, unknown> }
  | { type: "sql"; query: QueryRecord }
  | { type: "chart"; chart: ChartArtifact }
  | { type: "clarification"; question: string; options: string[] }
  | { type: "answer"; answer: Answer }
  | { type: "report_section"; index: number; title: string; markdown: string; chart_ids: string[]; query_ids: string[] }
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
