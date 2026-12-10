# 0072 - CI pins actions by SHA and keeps the eval suite manual

Status: accepted (2026-12-07)

## Context
The pipeline runs on every push, so a moved action tag would change what runs on the repo's
token. The eval suite calls the Anthropic API and costs money, and forks and new clones have no
key.

## Decision
- Every `uses:` is pinned to a full commit SHA with the version in a comment. uv is pinned to
  the version in the Dockerfile (0.13.5), Python 3.12. Workflow installs use
  `uv sync --locked`, which fails when `uv.lock` is out of date; the Dockerfile uses
  `uv sync --frozen`.
- `ci.yml` (push, pull request): lint, format check, pyright and pytest in one job (Docker is
  on the runner for Testcontainers; the pgvector image is pulled first), and a separate web job
  (Node 24, `npm ci`, `npm run build`). Read-only token permissions.
- `eval.yml` runs only on manual dispatch. It checks for the `ANTHROPIC_API_KEY` secret first
  and skips with a notice when it is missing; otherwise it starts the databases, seeds full
  scale, runs `uv run python -m analyst.evals run` (non-zero exit on a gate failure fails the
  job) and uploads `evals/reports` even when the gate fails.
- Both files are checked with actionlint (`rhysd/actionlint:1.7.7`), since they cannot run
  locally.

## Consequences
Action updates are deliberate (bump the SHA and comment). Evals are never a merge gate; a human
runs them and reads the uploaded report.
