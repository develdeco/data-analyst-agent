import type { Cell, EvalCandidate } from "../api/types";

const grouped = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const plain = new Intl.NumberFormat("en-US", { maximumFractionDigits: 6, useGrouping: false });

/** Identifier-like columns are not quantities: no thousands separators. */
export function isIdColumn(name: string): boolean {
  return /(^|_)(id|key|code|number|no|zip|year)$/i.test(name);
}

export function formatCell(value: Cell, column: string): string {
  if (value === null) return "-";
  if (typeof value === "number") return isIdColumn(column) ? plain.format(value) : grouped.format(value);
  if (typeof value === "boolean") return value ? "true" : "false";
  return value;
}

export function formatInt(n: number): string {
  return new Intl.NumberFormat("en-US", { maximumFractionDigits: 0 }).format(n);
}

export function formatCost(usd: number): string {
  if (usd === 0) return "$0";
  return usd < 0.01 ? `$${usd.toFixed(4)}` : `$${usd.toFixed(2)}`;
}

export function formatDuration(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)} s`;
  return `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`;
}

export function formatTime(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function isNumeric(value: Cell): boolean {
  return typeof value === "number";
}

export const ROLE_LABEL: Record<string, string> = {
  finance: "Finance analyst",
  regional_emea: "Regional manager, EMEA",
};

export const STATUS_LABEL: Record<string, string> = {
  running: "Running",
  answered: "Answered",
  needs_clarification: "Needs clarification",
  cannot_answer: "Cannot answer",
  refused: "Refused",
  error: "Error",
  cancelled: "Cancelled",
};

/** A candidate as one case of evals/datasets (see src/analyst/evals/dataset.py), to paste
 * under `cases:`. JSON strings are valid YAML double-quoted scalars. */
export function candidateYaml(c: EvalCandidate): string {
  const q = (s: string) => JSON.stringify(s);
  const lines = [
    `- id: ${q(`user-${c.candidate_id}`)}`,
    "  category: aggregation  # review: pick the real category",
    "  difficulty: medium  # review",
    `  role: ${c.role}`,
    "  turns:",
    ...c.turns.map((t) => `    - ${q(t)}`),
    "  expected: answer",
  ];
  if (c.agent_sql) {
    lines.push(
      "  # the agent's SQL was marked wrong: replace it with the correct gold SQL",
      "  gold_sql: |-",
      ...c.agent_sql.split("\n").map((l) => `    ${l}`.trimEnd()),
    );
  }
  if (c.note) lines.push(`  notes: ${q(c.note)}`);
  lines.push(`  tags: [user-feedback]`);
  return lines.join("\n") + "\n";
}
