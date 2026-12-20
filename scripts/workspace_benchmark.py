"""Measure in-process reads against synthetic data in a disposable, empty API stack.

Run inside the API container as described in Docs/VERIFICATION.md. No HTTP,
browser time, worker or provider calls are included. Roll back every sample set.
"""

import argparse
import asyncio
import json
import statistics
import time
from uuid import uuid4

from sqlalchemy import select, text

from app.api.routes.issues import list_issues
from app.api.routes.repos import list_repositories
from app.api.routes.runs import list_runs
from app.db.models import AgentRun, AgentStep, Installation, Issue, Plan, Repository, RepositoryIndex
from app.db.session import AsyncSessionLocal
from app.services.auth import CurrentUser


async def seed(db):
    if await db.scalar(select(Repository.id).limit(1)):
        raise RuntimeError("Use an empty, disposable stack. This workspace already contains repositories.")
    installation, repo = uuid4(), uuid4()
    db.add(Installation(id=installation, github_installation_id=str(installation), account_name="bench"))
    await db.flush()
    db.add(Repository(id=repo, installation_id=installation, owner="bench", name="source", last_indexed_sha="1" * 40))
    await db.flush()
    db.add(RepositoryIndex(
        repository_id=repo, commit_sha="1" * 40, source_path="/tmp/dummy", content_fingerprint="d" * 40,
        files_indexed=250, chunks_indexed=1500, chunker_version="bench",
    ))
    await db.execute(text("""
        INSERT INTO code_chunks (
            id, repository_id, file_path, chunk_type, chunk_text, embedding,
            embedding_provider, embedding_model, embedding_dimensions, commit_sha
        )
        SELECT gen_random_uuid(), :repo, 'src/mod'||(i%250)||'.py', 'code',
               repeat('def main(): pass ',128), array_fill(0.01::real,ARRAY[1536])::vector,
               'mock', 'mock-embedding', 1536, repeat('1',40)
          FROM generate_series(1,1500) i
    """), {"repo": repo})
    for i in range(100):
        issue = Issue(id=uuid4(), repository_id=repo, number=i + 1, title=f"Review #{i}",
                      body_text="x" * 500, status="agent_ready")
        db.add(issue)
        await db.flush()
        plan = Plan(id=uuid4(), issue_id=issue.id, approval_status="waiting", plan_json={
            "summary": "Plan", "files_to_modify": ["src/file.py"], "context": {"snippets": ["abc" * 1000] * 4},
        })
        db.add(plan)
        await db.flush()
        run = AgentRun(id=uuid4(), issue_id=issue.id, plan_id=plan.id, state="WAIT_FOR_APPROVAL")
        db.add(run)
        await db.flush()
        db.add_all([AgentStep(run_id=run.id, step_name="RETRIEVE_CONTEXT", status="succeeded",
                              output_json={"content": "xyz" * 2000}) for _ in range(10)])
    await db.flush()


async def history(db):
    """Add completed local reviews in bulk to study inbox query cost with history."""
    await db.execute(text("""
        INSERT INTO issues (id, repository_id, number, title, risk_score, status, created_at)
        SELECT gen_random_uuid(), (SELECT id FROM repositories LIMIT 1), i, 'Task '||i, 0, 'agent_ready',
               now() - i * interval '1 minute' FROM generate_series(101,5000) i
    """))
    await db.execute(text("""
        INSERT INTO plans (id, issue_id, plan_json, approval_status, version)
        SELECT gen_random_uuid(), id, (SELECT plan_json FROM plans LIMIT 1), 'approved', 1
          FROM issues WHERE number > 100
    """))
    await db.execute(text("""
        INSERT INTO agent_runs (id, issue_id, plan_id, state, total_tokens, total_cost, started_at, completed_at)
        SELECT gen_random_uuid(), issue_id, p.id, 'LOCAL_REVIEWED', 0, 0, i.created_at, i.created_at
          FROM plans p JOIN issues i ON p.issue_id = i.id WHERE i.number > 100
    """))
    await db.execute(text("""
        INSERT INTO agent_steps (id, run_id, step_name, status, created_at)
        SELECT gen_random_uuid(), id, 'RETRIEVE_CONTEXT', 'succeeded', started_at + n * interval '1 second'
          FROM agent_runs CROSS JOIN generate_series(1,10) n WHERE state = 'LOCAL_REVIEWED'
    """))
    await db.execute(text("""
        INSERT INTO pull_requests (id, run_id, repository_id, pr_number, url, status, risk_score, created_at)
        SELECT gen_random_uuid(), r.id, i.repository_id, -i.number, 'local://' || r.id, 'draft', 0, r.started_at
          FROM agent_runs r JOIN issues i ON r.issue_id = i.id WHERE r.state = 'LOCAL_REVIEWED'
    """))
    await db.execute(text("ANALYZE issues, plans, agent_runs, agent_steps, pull_requests"))


async def verify_page(db, user):
    from app.api.routes.workspace import get_queue

    # The oldest initial plan is beyond page one. A display optimization
    # must never limit search or counts to already-visible rows.
    first = await get_queue(db=db, current_user=user)
    assert len(first["items"]) == 40 and first["total"] in (100, 5000)
    issue = await db.scalar(select(Issue.id).where(Issue.number == 1))
    assert issue not in {item["id"] for item in first["items"]}
    plan = await db.scalar(select(Plan).where(Plan.issue_id == issue))
    plan.plan_json = {**plan.plan_json, "source": {"commit_sha": "123feed" * 5 + "abcde"}, "proposal": {"kind": "exact"}}
    await db.flush()
    filtered = await get_queue(db=db, current_user=user, q="123feed")
    assert filtered["counts"]["all"] == filtered["total"] == 1
    match, = filtered["items"]
    assert match["id"] == issue and match["edit_origin"] == "exact"
    assert match["source_ref"] == plan.plan_json["source"]["commit_sha"]
    assert first["counts"]["attention"] == 100 and first["counts"]["done"] == first["total"] - 100
    print("Off-page revision search, counts and origin passed.")
    primary = await db.scalar(select(Repository.id))
    extra, alias = uuid4(), uuid4()
    db.add(Installation(id=extra, github_installation_id="oauth:bench", account_name="bench"))
    await db.flush()
    db.add(Repository(id=alias, installation_id=extra, owner="BENCH", name="source"))
    await db.flush()
    for repository_id, number in [(primary, -1), (alias, -1), (alias, 1)]:
        db.add(Issue(repository_id=repository_id, number=number, title="Alias check"))
    await db.flush()
    repo, = await list_repositories(db=db, current_user=user)
    assert repo["issue_count"] == first["total"] + 2 and len(repo["alias_ids"]) == 2
    print("Distinct upstream issues and independent local tasks passed.")


async def main(with_history):
    user = CurrentUser(username="benchmark", role="owner")
    async with AsyncSessionLocal() as db:
        try:
            await seed(db)
            if with_history:
                await history(db)

            async def measure(name, fn, **kwargs):
                samples = []
                for _ in range(8):
                    db.expunge_all()
                    start = time.perf_counter()
                    result = await fn(db=db, current_user=user, **kwargs)
                    encoded = json.dumps(result, default=str, separators=(",", ":")).encode()
                    samples.append(round(1000 * (time.perf_counter() - start), 1))
                print(json.dumps({"route": name, "median_ms": statistics.median(samples[1:]),
                                  "bytes": len(encoded), "samples": samples[1:]}), flush=True)

            await measure("repos", list_repositories)
            await measure("runs", list_runs, limit=80)
            await measure("issues", list_issues, limit=300)
            # Older revisions lack this route. Never hide other import errors.
            try:
                from app.api.routes.workspace import get_workspace
            except ModuleNotFoundError as error:
                if error.name != "app.api.routes.workspace":
                    raise
            else:
                await measure("workspace", get_workspace)
                await verify_page(db, user)
        finally:
            await db.rollback()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--history", action="store_true", help="Use a 5,000-task, 50,000-event fixture.")
    asyncio.run(main(parser.parse_args().history))
