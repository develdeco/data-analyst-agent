# --- web build ---------------------------------------------------------------
FROM node:24-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# --- app ---------------------------------------------------------------------
FROM python:3.12-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.13.5 /uv /uvx /bin/
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY semantic ./semantic
COPY evals ./evals
RUN uv sync --frozen --no-dev
COPY --from=web /web/dist ./web/dist
# Runtime files: src (including the chart-render child process analyst.reports._render_child),
# semantic/ (semantic layer), evals/ (dataset and thresholds), web/dist (the built SPA).
# The app runs as an unprivileged user; only the model cache and the eval reports are writable.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --home-dir /app --no-create-home \
        --shell /usr/sbin/nologin app \
    && mkdir -p /app/.cache/fastembed /app/evals/reports \
    && chown -R app:app /app/.cache /app/evals/reports
USER app
ENV PATH="/app/.venv/bin:$PATH" HOST=0.0.0.0 PORT=8000 \
    FASTEMBED_CACHE_DIR=/app/.cache/fastembed
EXPOSE 8000
CMD ["python", "-m", "analyst.api"]
