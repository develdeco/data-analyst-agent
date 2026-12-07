import type { Cell, EvalCandidate } from "../api/types";

// Ratios are the evidence a verified "1.23%" is checked against: keep their digits.
const grouped = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const fractions = new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 });
const small = new Intl.NumberFormat("en-US", { maximumSignificantDigits: 4 });
const plain = new Intl.NumberFormat("en-US", { maximumFractionDigits: 6, useGrouping: false });

/** Identifier-like columns are not quantities: no thousands separators. */
export function isIdColumn(name: string): boolean {
  return /(^|_)(id|key|code|number|no|zip|year)$/i.test(name);
}

export function formatCell(value: Cell, column: string): string {
  if (value === null) return "-";
  if (typeof value === "number") return isIdColumn(column) ? plain.format(value) : formatNumber(value);
  if (typeof value === "boolean") return value ? "true" : "false";
  return value;
}

/**
 * One formatter per result column, so a column reads consistently ("3,109,377.50" above
 * "3,250,330.00", not "3,109,377.5" above "3,250,330"). Columns holding values below 1
 * (ratios, shares) keep per-value precision so their digits survive.
 */
export function columnFormatter(values: Cell[], column: string): (value: Cell) => string {
  const nums = values.filter((v): v is number => typeof v === "number");
  if (isIdColumn(column) || nums.length === 0 || nums.some((v) => v !== 0 && Math.abs(v) < 1)) {
    return (v) => formatCell(v, column);
  }
  const decimals = Math.max(...nums.map(decimalPlaces));
  const fmt = new Intl.NumberFormat("en-US", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
  return (v) => (typeof v === "number" ? fmt.format(v) : formatCell(v, column));
}

/** Decimal places worth showing for a large value: 0 for integers, else 2. */
function decimalPlaces(v: number): number {
  return Number.isInteger(v) ? 0 : 2;
}

/** Two decimals for large values; four digits of precision where the value is small. */
export function formatNumber(v: number): string {
  const a = Math.abs(v);
  if (a === 0 || a >= 1000) return grouped.format(v);
  return (a < 1 ? small : fractions).format(v);
}

/** "Finance analyst: sees every region" -> "Sees every region" (the role is named beside it). */
export function describeRole(description: string): string {
  const text = description.replace(/^[^:]*:\s*/, "");
  return text.charAt(0).toUpperCase() + text.slice(1);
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
  return d.toLocaleString("en-US", {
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
    // EvalCase rejects expected=answer without gold_sql, so there is always a block
    c.agent_sql
      ? "  # the agent's SQL was marked wrong: replace it with the correct gold SQL"
      : "  # TODO: no SQL was recorded for this run; write the gold SQL",
    "  gold_sql: |-",
    ...(c.agent_sql ? c.agent_sql.split("\n") : ["select 1  # TODO"]).map((l) =>
      `    ${l}`.trimEnd(),
    ),
  ];
  if (c.note) lines.push(`  notes: ${q(c.note)}`);
  lines.push(`  tags: [user-feedback]`);
  return lines.join("\n") + "\n";
}
