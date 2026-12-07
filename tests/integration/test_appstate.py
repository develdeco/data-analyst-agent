"""App-state store contract, run against both implementations."""

from collections.abc import Iterator

import pytest

from analyst.appstate.store import AppStore, InMemoryStore, PostgresStore, ReportRecord
from analyst.domain import Role, RunSummary
from tests.conftest import PgUrls


@pytest.fixture(params=["memory", "postgres"])
def store(request: pytest.FixtureRequest) -> Iterator[AppStore]:
    if request.param == "memory":
        yield InMemoryStore()
        return
    urls: PgUrls = request.getfixturevalue("pg_urls")
    pg = PostgresStore(urls.appstate)
    pg.migrate()
    pg.migrate()  # idempotent
    yield pg
    pg.close()


def _run(run_id: str, role: Role) -> RunSummary:
    return RunSummary(
        run_id=run_id,
        thread_id=f"thr_{run_id}",
        kind="report",
        role=role,
        question="brief",
        status="answered",
    )


@pytest.mark.integration
def test_reports_are_listed_newest_first_and_scoped_by_role(store: AppStore) -> None:
    for i, role in enumerate([Role.FINANCE, Role.REGIONAL_EMEA, Role.FINANCE]):
        run_id = f"run_rep_{id(store)}_{i}"
        store.create_thread(thread_id=f"thr_{run_id}", role=role, user_name="demo", title="t")
        store.save_run(_run(run_id, role))
        store.save_report(
            ReportRecord(
                report_id=f"rep_{id(store)}_{i}",
                run_id=run_id,
                title=f"Report {i}",
                markdown="# r",
                html="<h1>r</h1>",
                brief=f"brief {i}",
            )
        )
    finance = [
        r
        for r in store.list_reports(role=Role.FINANCE)
        if r.report_id.startswith(f"rep_{id(store)}")
    ]
    assert [r.title for r in finance] == ["Report 2", "Report 0"]
    assert all(r.role == Role.FINANCE for r in finance)
    got = store.get_report(f"rep_{id(store)}_1")
    assert got is not None
    assert got.role == Role.REGIONAL_EMEA
    assert got.brief == "brief 1"
