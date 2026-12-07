import type { QueryRecord } from "../api/types";
import { columnFormatter, formatInt } from "../lib/format";

const MAX_RENDERED_ROWS = 200;

export function ResultTable({ query }: { query: QueryRecord }) {
  if (query.columns.length === 0) return null;
  const shown = query.rows.slice(0, MAX_RENDERED_ROWS);
  const total = Math.max(query.row_count, query.rows.length);
  const numeric = query.columns.map((_, i) => isNumberColumn(query, i));
  const formatters = query.columns.map((c, i) =>
    columnFormatter(
      shown.map((row) => row[i] ?? null),
      c.name,
    ),
  );
  const partial = query.truncated || shown.length < total;
  return (
    <div className="result">
      <div className="table-scroll" tabIndex={0} role="region" aria-label="Query result">
        <table className="data">
          <thead>
            <tr>
              {query.columns.map((c, i) => (
                <th key={c.name} className={numeric[i] ? "num" : ""} scope="col">
                  {c.name}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {shown.map((row, r) => (
              <tr key={r}>
                {row.map((cell, i) => (
                  <td
                    key={i}
                    className={
                      (numeric[i] ? "num " : "") + (cell === null ? "null" : "")
                    }
                  >
                    {formatters[i]?.(cell) ?? ""}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="table-note">
        {partial
          ? `Showing the first ${formatInt(shown.length)} of ${formatInt(total)}${query.truncated ? "+" : ""} rows.`
          : `${formatInt(total)} ${total === 1 ? "row" : "rows"}.`}
      </p>
    </div>
  );
}

function isNumberColumn(q: QueryRecord, i: number): boolean {
  const values = q.rows.map((r) => r[i]).filter((v) => v !== null);
  return values.length > 0 && values.every((v) => typeof v === "number");
}
