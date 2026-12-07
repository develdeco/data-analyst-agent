# 0071 - Local Langfuse is a second compose file, not a profile

Status: accepted (2026-12-07)

## Context
The goal is `up` and traces appear, with no account. Langfuse v3 needs six services, and the
`api` service must receive the Langfuse keys and URLs only when Langfuse is running. A compose
profile can add services but cannot add environment variables to a service that exists without
the profile, and putting the keys on `api` unconditionally would make a plain `docker compose
up` try to export to a host that does not exist.

## Decision
`docker-compose.tracing.yml` is merged over `docker-compose.yml`
(`docker compose -f docker-compose.yml -f docker-compose.tracing.yml up -d`). It adds the six
Langfuse services (images pinned: Langfuse 3.227.1, ClickHouse 26.3.62.3, Redis 7.4.12,
Postgres 17.12, MinIO by digest because the image only has a floating tag) and the Langfuse
variables for `api`. `LANGFUSE_INIT_*` creates the demo organization, project, user and the key
pair, so there is nothing to sign up for. Only the Langfuse UI port is published
(`LANGFUSE_PORT`, default 3000); service names are prefixed `langfuse-` and volumes are their
own. The demo credentials are public values, for local use only.

## Consequences
The default stack is unchanged. Two `-f` flags are needed to turn tracing on. The first start
takes 2-3 minutes while ClickHouse migrates, and `api` does not wait for Langfuse (early
traces may be dropped, the app is unaffected).
