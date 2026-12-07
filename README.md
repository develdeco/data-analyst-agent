# data-analyst-agent

Ask a business question in plain English and get back a verified answer, the SQL behind
it, the result table and a chart. A LangGraph agent retrieves schema and metric
definitions from a semantic layer, writes read-only SQL that is validated before it
runs, executes it on Postgres as the user's own database role, and checks every number
in its prose against the query results.

Status: work in progress. Full documentation, architecture and eval results land with
the first complete eval run.

## Run it

Requires Docker. Put your key in `.env` (see `.env.example`), then:

```
docker compose up --build
```

Open http://localhost:8000 and pick a demo role.

Development setup, tests and evals: see `AGENTS.md`.
