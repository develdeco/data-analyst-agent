import { useMemo, useState } from "react";
import type { SemanticLayer } from "../api/types";
import { Empty, ErrorBanner, Spinner, SqlBlock } from "../components/basics";

function matches(q: string, ...parts: (string | string[] | undefined | null)[]): boolean {
  if (!q) return true;
  const hay = parts
    .flat()
    .filter((p): p is string => typeof p === "string")
    .join(" ")
    .toLowerCase();
  return q
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((w) => hay.includes(w));
}

export function SemanticPanel({
  layer,
  error,
}: {
  layer: SemanticLayer | null;
  error: string | null;
}) {
  const [query, setQuery] = useState("");
  const f = useMemo(() => {
    if (!layer) return null;
    return {
      metrics: layer.metrics.filter((m) =>
        matches(query, m.name, m.label, m.description, m.sql, m.synonyms, m.unit),
      ),
      tables: layer.tables
        .map((t) => {
          const tableHit = matches(query, t.name, t.description, t.grain);
          const columns = t.columns.filter((c) =>
            matches(query, t.name, c.name, c.description, c.synonyms, c.type),
          );
          return { t, columns: tableHit ? t.columns : columns };
        })
        .filter((x) => x.columns.length > 0 || matches(query, x.t.name, x.t.description)),
      dimensions: layer.dimensions.filter((d) =>
        matches(query, d.name, d.expr, d.description, d.values, d.synonyms),
      ),
      joins: layer.joins.filter((j) => matches(query, j.left, j.right, j.relationship)),
      ambiguous: layer.ambiguous_terms.filter((a) =>
        matches(query, a.term, a.candidates, a.note, a.default),
      ),
      verified: layer.verified_queries.filter((v) => matches(query, v.question, v.sql)),
    };
  }, [layer, query]);

  if (error) return <ErrorBanner title="Could not load the semantic layer">{error}</ErrorBanner>;
  if (!layer || !f) return <Spinner label="Loading" />;
  const none =
    !f.metrics.length &&
    !f.tables.length &&
    !f.dimensions.length &&
    !f.joins.length &&
    !f.ambiguous.length &&
    !f.verified.length;

  return (
    <section className="semantic">
      <div className="semantic-head">
        <div>
          <p className="muted">
            What the analyst knows about {layer.company.name}: version {layer.version}, data
            complete through {layer.calendar.data_complete_through}, today is{" "}
            {layer.calendar.current_date} ({layer.calendar.reporting_timezone}).
          </p>
        </div>
        <div className="search">
          <label htmlFor="sem-search" className="sr-only">
            Search the semantic layer
          </label>
          <input
            id="sem-search"
            type="search"
            placeholder="Search metrics, tables, columns, terms"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
      </div>
      {none && <Empty title="Nothing matches">Try a different word, such as a metric name.</Empty>}

      {f.metrics.length > 0 && (
        <>
          <h2>Metrics ({f.metrics.length})</h2>
          {f.metrics.map((m) => (
            <article key={m.name} className="sem-card">
              <header>
                <h3>{m.label}</h3>
                <code>{m.name}</code>
                {m.unit && <span className="muted">{m.unit}</span>}
              </header>
              <p>{m.description}</p>
              {m.synonyms.length > 0 && (
                <p className="muted small">Also called: {m.synonyms.join(", ")}</p>
              )}
              {m.dimensions.length > 0 && (
                <p className="muted small">Dimensions: {m.dimensions.join(", ")}</p>
              )}
              <SqlBlock sql={m.sql} title="SQL definition" />
              {m.series_sql && <SqlBlock sql={m.series_sql} title="SQL for a time series" />}
            </article>
          ))}
        </>
      )}

      {f.tables.length > 0 && (
        <>
          <h2>Tables ({f.tables.length})</h2>
          {f.tables.map(({ t, columns }) => (
            <details key={t.name} className="sem-card" open={!!query}>
              <summary>
                <code>{t.name}</code>
                <span className="muted"> {t.description}</span>
              </summary>
              {t.grain && <p className="muted small">Grain: {t.grain}</p>}
              {t.primary_key.length > 0 && (
                <p className="muted small">Primary key: {t.primary_key.join(", ")}</p>
              )}
              <div className="table-scroll" tabIndex={0} role="region" aria-label={`${t.name} columns`}>
                <table className="data">
                  <thead>
                    <tr>
                      <th scope="col">Column</th>
                      <th scope="col">Type</th>
                      <th scope="col">Description</th>
                      <th scope="col">Sensitive</th>
                    </tr>
                  </thead>
                  <tbody>
                    {columns.map((c) => (
                      <tr key={c.name}>
                        <td>
                          <code>{c.name}</code>
                        </td>
                        <td>{c.type}</td>
                        <td>
                          {c.description}
                          {c.synonyms.length > 0 && (
                            <span className="muted small"> (also: {c.synonyms.join(", ")})</span>
                          )}
                        </td>
                        <td>{c.sensitive ? <span className="badge tone-warn">sensitive</span> : ""}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          ))}
        </>
      )}

      {f.dimensions.length > 0 && (
        <>
          <h2>Dimensions ({f.dimensions.length})</h2>
          {f.dimensions.map((d) => (
            <article key={d.name} className="sem-card">
              <header>
                <h3>{d.name}</h3>
                <code>{d.expr}</code>
              </header>
              <p>{d.description}</p>
              {d.values.length > 0 && <p className="muted small">Values: {d.values.join(", ")}</p>}
              {d.synonyms.length > 0 && (
                <p className="muted small">Also called: {d.synonyms.join(", ")}</p>
              )}
            </article>
          ))}
        </>
      )}

      {f.joins.length > 0 && (
        <>
          <h2>Joins ({f.joins.length})</h2>
          <ul className="plain">
            {f.joins.map((j, i) => (
              <li key={i}>
                <code>{j.left}</code> to <code>{j.right}</code>{" "}
                <span className="muted">({j.relationship.replace(/_/g, " ")})</span>
              </li>
            ))}
          </ul>
        </>
      )}

      {f.ambiguous.length > 0 && (
        <>
          <h2>Ambiguous terms ({f.ambiguous.length})</h2>
          {f.ambiguous.map((a) => (
            <article key={a.term} className="sem-card">
              <header>
                <h3>{a.term}</h3>
                <span className={`badge tone-${a.resolution === "clarify" ? "warn" : "info"}`}>
                  {a.resolution === "clarify" ? "asks the user" : `defaults to ${a.default}`}
                </span>
              </header>
              <p className="muted small">Could mean: {a.candidates.join(", ")}</p>
              {a.note && <p>{a.note}</p>}
            </article>
          ))}
        </>
      )}

      {f.verified.length > 0 && (
        <>
          <h2>Verified queries ({f.verified.length})</h2>
          {f.verified.map((v, i) => (
            <article key={i} className="sem-card">
              <h3>{v.question}</h3>
              <SqlBlock sql={v.sql} />
            </article>
          ))}
        </>
      )}

      {!query && layer.conventions.length > 0 && (
        <>
          <h2>Conventions</h2>
          <ul>
            {layer.conventions.map((c, i) => (
              <li key={i}>{c}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
