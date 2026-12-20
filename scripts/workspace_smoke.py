#!/usr/bin/env python3
"""Check local startup, optionally exercising review workflows in a disposable stack."""

from __future__ import annotations

import argparse
import http.client
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def port(binding: str) -> int:
    address = binding.strip().rsplit(":", 1)[-1]
    if not address.isdecimal() or not 0 < int(address) < 65536:
        raise argparse.ArgumentTypeError("Expected a local port or a Compose port binding.")
    return int(address)


def call(
    number: int, path: str, *, method: str = "GET", body: dict | None = None,
    expected: tuple[int, ...] = (200,), raw: bool = False, timeout: float = 15,
):
    # No automatic redirects, proxy settings, cookies, credentials or .env access.
    conn = http.client.HTTPConnection("127.0.0.1", number, timeout=timeout)
    try:
        data = None if body is None else json.dumps(body).encode()
        conn.request(method, path, data, {"Content-Type": "application/json"} if data else {})
        response = conn.getresponse()
        require(response.status in expected, f"{method} {path} returned HTTP {response.status}, expected {expected}.")
        payload = response.read(4_000_001)
        require(len(payload) <= 4_000_000, "The local response exceeded the test limit.")
        return payload if raw else json.loads(payload)
    finally:
        conn.close()


class WorkspacePage(HTMLParser):
    base: str | None = None
    state: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.base = dict(attrs).get("data-api-base")
        if tag == "main":
            self.state = dict(attrs).get("data-workspace-state")


def verify_page(api: int, page: bytes) -> bool:
    """The web server also returns 200 when it cannot reach the API."""
    html = WorkspacePage()
    html.feed(page.decode("utf-8", errors="replace"))
    html.close()
    if not html.base or not html.state:
        raise ValueError("The web port did not return the current RepoPilot app. Check the port and web image.")
    url = urlsplit(html.base)
    if url.hostname in {"localhost", "127.0.0.1", "::1"} and url.port != api:
        raise ValueError("NEXT_PUBLIC_API_URL differs from the published API port. Check the web service configuration.")
    if html.state == "signin":
        # This local endpoint only builds the authorization URL. Never follow
        # it or send the nonce, cookies or other credentials outside this check.
        login = call(api, "/auth/github/login")
        if not isinstance(login, dict) or login.get("status") != "configured" or not login.get("authorize_url"):
            raise ValueError("Sign-in is required but GitHub OAuth is missing. Check the local environment or configure OAuth.")
        return False
    require(html.state == "loaded", "The web app could not load the workspace. Check INTERNAL_API_URL and web logs.")
    return True


def verify_services(api: int) -> int:
    """A generic HTTP 200 or a partial response from an older API is insufficient."""
    readiness = call(api, "/ready", expected=(200, 503), timeout=8)
    checks = readiness.get("checks") if isinstance(readiness, dict) else None
    require(isinstance(checks, dict), "The API did not return a readiness report. Check the API port.")
    if checks.get("worker") == "version mismatch":
        raise ValueError("The API and worker use different plan formats. Restart both from the same release.")
    required = ("database", "schema", "redis", "worker", "sandbox", "repository_storage", "artifact_storage")
    failed = [name for name in required if checks.get(name) != "ok"]
    require(not failed, f"Check {', '.join(failed)}.")
    require(readiness.get("status") == "ready" and all(state == "ok" for state in checks.values()),
            "The API reports additional checks that are not ready.")
    return len(checks)


def startup(api: int, web: int, deadline: float) -> None:
    reason = "No response."
    while time.monotonic() < deadline:
        try:
            count = verify_services(api)
            page = call(web, "/", raw=True)
            loaded = verify_page(api, page)
            status = "Workspace loaded." if loaded else "Sign-in required. OAuth is configured."
            print(f"RepoPilot ready. {count} service checks passed. {status}")
            print(f"Workspace    http://localhost:{web}/")
            print(f"Readiness    http://localhost:{api}/ready")
            print(f"API docs     http://localhost:{api}/docs")
            return
        except (RuntimeError, KeyError, OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
            reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
            time.sleep(1)
    raise RuntimeError(f"Startup timed out. {reason} Inspect docker compose ps and docker compose logs.")


def fixture_git(folder: Path | str, *args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=local@example.test", "-c", "commit.gpgsign=false",
         "-c", "core.autocrlf=false", "-c", "core.hooksPath=/dev/null", *args],
        input=data, cwd=folder, check=True, capture_output=True,
        env={key: value for key, value in os.environ.items() if not key.startswith("GIT_")},
    ).stdout


def verify_download(
    api: int, repository: str, run: str, patch: dict, filename: str, old: str, new: str,
    added: dict[str, str] | None = None,
) -> None:
    diff = call(api, f"/runs/{run}/artifacts/{patch['artifact_id']}", raw=True)
    require(diff == patch["diff"].encode(), "The exported patch differs from the displayed patch.")
    source = call(api, f"/local/{repository}/source.zip", raw=True)
    with zipfile.ZipFile(io.BytesIO(source)) as archive:
        require(archive.getinfo(filename).file_size < 4096, "Unexpected source file size.")
        original = archive.read(filename)
    require(original.count(old.encode()) == 1, "The original source differs from the fixture.")
    with tempfile.TemporaryDirectory(prefix="repopilot-replay-") as folder:
        file = Path(folder, filename)
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(original)
        # Replay the exact artifact in a clean root. No downloaded program is run on the host.
        fixture_git(folder, "init", "--quiet")
        for flags in (["--check"], []):
            fixture_git(folder, "apply", *flags, "-", data=diff)
        require(file.read_bytes() == original.replace(old.encode(), new.encode()), "The exported patch did not reproduce the edit.")
        for name, content in (added or {}).items():
            require(Path(folder, name).read_bytes() == content.encode(), "The patch did not reproduce the new test.")


def compare_check(
    api: int, run: str, review: dict, expected: str, deadline: float, test_paths: list[str] | None = None,
    *, verify_retries: bool = False, expected_output: str = "2 failed, 1 passed",
) -> None:
    """Replay requests coalesce and comparison output has no authority over patch checks."""
    check = review["checks"][0]
    patch_hash = review["patch"]["patch_hash"]
    path = f"/runs/{run}/checks/{check['id']}/compare"
    if verify_retries and not test_paths:
        call(api, path, method="POST", body={"patch_hash": "0" * 64}, expected=(409,))
    if test_paths:
        require(review["regression_tests"] == test_paths, "Missing regression test files.")
        if verify_retries:
            call(api, path, method="POST", body={"patch_hash": patch_hash, "test_paths": ["window.py"]}, expected=(409,))

    def request() -> dict:
        body = {"patch_hash": patch_hash, **({"test_paths": test_paths} if test_paths else {})}
        return call(api, path, method="POST", body=body, expected=(202,))

    # Exercise a stale hash and a completed retry on the original, and
    # simultaneous requests on the regression job. Both share the account
    # quota with before-edit checks and the subsequent MCP exercise.
    if verify_retries and test_paths:
        with ThreadPoolExecutor(max_workers=2) as pool:
            requests = [pool.submit(request) for _ in range(2)]
        ids = {future.result()["job_id"] for future in requests}
    else:
        ids = {request()["job_id"]}
    require(len(ids) == 1, "Concurrent comparison requests duplicated work.")
    while time.monotonic() < deadline:
        latest = call(api, f"/runs/{run}/review")
        require(len(review["checks"]) == len(latest["checks"]), "A comparison was counted as a patch check.")
        compare = latest["checks"][0]["regression" if test_paths else "comparison"]
        if compare and compare["status"] not in {"queued", "running"}:
            break
        time.sleep(0.3)
    else:
        raise RuntimeError("Timed out waiting for original results.")
    require(compare["status"] == expected and compare["job_id"] in ids, "Wrong original result.")
    for key in ("validation", "scan", "patch", "progress"):
        require(review[key] == latest[key], f"Comparison mutated patch {key}.")
    log = call(api, f"/runs/{run}/artifacts/{compare['artifact_id']}")
    if test_paths:
        require(check["comparison"] == latest["checks"][0]["comparison"], "Regression run overwrote the original run.")
        require(log["test_paths"] == test_paths and expected_output in log["stdout"], "Unexpected regression result.")
    require(log["compared_patch_hash"] == patch_hash and log["command"] == check["command"], "Comparison log mismatch.")
    require(log["validation_id"] == check["id"] and log["snapshot_hash"] == compare["snapshot_hash"],
            "Comparison is missing source or validation identity.")
    if verify_retries and not test_paths:
        require(request()["job_id"] in ids, "Completed comparison executed twice.")


def check_task(
    api: int, issue: str, filename: str, old: str, new: str, deadline: float, added: dict[str, str] | None = None,
    *, origin: str = "supplied", directory: str = ".", original_job: str | None = None,
) -> tuple[str, str]:
    task = call(api, f"/workspace/tasks/{issue}")
    item = task["task"]
    require(task["issue"]["plan"]["plan"]["working_directory"] == directory, "Unexpected directory in the plan.")
    run, plan = item["run_id"], item["plan_id"]
    require(len(task["history"]) == (2 if original_job else 1) and item["status"] == "approval", "Expected a plan awaiting approval.")
    planned_scope = call(api, f"/workspace/runs/{run}")["scope"]
    require(planned_scope["command_source"] == "plan", "A pending plan claimed an executed command.")
    review_path = f"/runs/{run}/review"
    preview = call(api, review_path)["patch"]
    require(preview and preview["verified"] and preview["origin"] == "proposed", "Missing proposed diff.")
    dispatch = f"/runs/{run}/execute"
    call(api, dispatch, method="POST", expected=(409,))
    call(api, f"/plans/{plan}/approve", method="POST", expected=(202,))
    call(api, dispatch, method="POST", expected=(202,))
    while time.monotonic() < deadline:
        current = call(api, f"/workspace/tasks/{issue}")["task"]
        if current["status"] == "local_review":
            break
        require(current["status"] in {"queued", "running"}, f"Run {run} stopped at {current['status']}. Inspect its activity.")
        time.sleep(0.4)
    else:
        raise RuntimeError(f"Run {run} did not reach local review in time.")
    review = call(api, review_path)
    patch = review["patch"]
    digest = preview["patch_hash"]
    require(patch["verified"] and patch["origin"] == "captured" and patch["patch_hash"] == digest,
            "The checked patch differs from the proposed change.")
    require(review["pr"]["local"] and not review["pr"]["url"] and not review["pr"]["ci_status"], "Expected a local review only.")
    for key in ("validation", "scan"):
        require(review[key]["status"] == "passed" and review[key]["patch_hash"] == digest, f"No matching {key} result.")
    require(review["checks"] and all(c["current"] and c["backend"] == "remote" for c in review["checks"]),
            "Missing isolated sandbox evidence.")
    log = call(api, f"/runs/{run}/artifacts/{review['checks'][0]['artifact_id']}")
    require(log["working_directory"] == directory, "Check did not run in the reviewed directory.")
    paths = sorted([filename, *(added or {})])
    require([file["path"] for file in patch["changed_files"]] == paths, "Unexpected write scope.")
    scope = call(api, f"/workspace/runs/{run}")["scope"]
    require(scope["kind"] == "recorded" and sorted(scope["paths"]) == paths and scope["count"] == len(paths),
            "Agent activity did not report the recorded files.")
    require(scope["command_source"] == "result" and scope["directory"] == directory
            and scope["commands"] == [c["command"] for c in review["checks"]],
            "Agent activity differs from the checked directory or commands.")
    require(item["source_ref"] == task["issue"]["plan"]["plan"]["source"]["commit_sha"]
            and item["edit_origin"] == origin, "Agent queue lost the edit origin or revision.")
    if original_job:
        check, = review["checks"]
        original = check["comparison"]
        require(original and original["job_id"] == original_job and original["status"] == "failed",
                "The original was re-run or lost after approval.")
        before = call(api, f"/runs/{original['source_run_id']}/artifacts/{original['artifact_id']}")
        require(before["scope_hash"] == original["scope_hash"] and before["command"] == check["command"]
                and before["working_directory"] == directory and "assert 5 == 0" in before["stdout"],
                "Incorrect evidence for the original failure.")
    else:
        compare_check(api, run, review, "passed" if added else "failed", deadline, verify_retries=bool(added))
    if added:
        compare_check(api, run, call(api, review_path), "failed", deadline, sorted(added), verify_retries=True)
    verify_download(api, item["repository_id"], run, patch, filename, old, new, added)
    if added:
        call(api, f"/local/checkout/{run}?patch_hash={digest}", expected=(409,))
    finish = {"patch_hash": digest, "finish": True}
    call(api, review_path, method="PATCH", body=finish, expected=(409,))
    progress = {"patch_hash": digest, "path": filename, "viewed": True, "note": "Replay verified."}
    call(api, review_path, method="PATCH", body={**progress, "patch_hash": "0" * 64}, expected=(409,))
    call(api, review_path, method="PATCH", body=progress)
    require(call(api, review_path)["progress"]["notes"][filename] == progress["note"], "Missing review note.")
    for name in added or {}:
        call(api, review_path, method="PATCH", body=finish, expected=(409,))
        call(api, review_path, method="PATCH", body={**progress, "path": name})
    call(api, review_path, method="PATCH", body=finish)
    require(call(api, f"/workspace/tasks/{issue}")["task"]["status"] == "reviewed", "Review did not finish.")
    print(f"{filename}   {digest[:12]}   approval, original comparison, checks, scan, export, git apply and review passed.")
    return run, digest


def check_committed_branch(api: int, deadline: float) -> None:
    old, new = "return rows[-count:]", "return rows[-count:] if count > 0 else []"
    added = {"test_empty.py": (
        "from window import tail\n\ndef test_zero():\n    assert tail([1, 2], 0) == []\n\n"
        "def test_negative():\n    assert tail([1, 2], -1) == []\n"
    )}
    with tempfile.TemporaryDirectory(prefix="repopilot-branch-") as folder:
        root = Path(folder, "rolling-window")
        root.mkdir()
        fixture_git(root, "init", "-q", "--initial-branch=main")
        source = root / "window.py"
        source.write_text(f"def tail(rows, count):\n    {old}\n")
        (root / "test_window.py").write_text("from window import tail\n\ndef test_tail():\n    assert tail([1, 2], 1) == [2]\n")
        fixture_git(root, "add", ".")
        fixture_git(root, "commit", "-qm", "base")
        fixture_git(root, "switch", "-qc", "codex/window")
        source.write_text(f"def tail(rows, count):\n    {new}\n")
        for name, body in added.items():
            (root / name).write_text(body)
        fixture_git(root, "add", ".")
        fixture_git(root, "commit", "-qm", "handle empty window")
        source.write_text("uncommitted work")
        output = Path(folder, "change.json")
        subprocess.run([
            sys.executable, str(Path(__file__).with_name("repopilot.py")), str(root), "--base", "main",
            "--title", "Handle zero and negative window sizes", "--output", str(output),
        ], env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, capture_output=True, check=True)
        payload = json.loads(output.read_text())
        require(source.read_text() == "uncommitted work", "Packaging changed local files.")
        require(payload["proposal"]["head_sha"] == fixture_git(root, "rev-parse", "HEAD").decode().strip(),
                "The branch tip changed during export.")
        result = call(api, "/local/import", body={**payload, "trusted": True}, method="POST", expected=(201,))
        repeat = call(api, "/local/import", body={**payload, "trusted": True}, method="POST", expected=(201,))
        require(repeat["issue_id"] == result["issue_id"], "A repeated import created a second task.")
        different = {**payload["proposal"], "excluded_changes": 1}
        call(api, "/local/import", body={**payload, "proposal": different, "trusted": True}, method="POST", expected=(422,))
        run, digest = check_task(api, result["issue_id"], "window.py", old, new, deadline, added, origin="branch")
        call(api, f"/local/checkout/{run}?patch_hash={'0' * 64}", expected=(409,))
        command = [
            sys.executable, str(Path(__file__).with_name("repopilot.py")), str(root), "--receive", run,
            "--patch", digest, "--port", str(api),
        ]
        isolated = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        refusal = subprocess.run([*command, "--apply"], env=isolated, capture_output=True)
        require(refusal.returncode and b"Unrecognized edits" in refusal.stderr and source.read_text() == "uncommitted work",
                "The checkout command must refuse conflicting edits.")
        copy = Path(folder, "clean")
        fixture_git(root, "worktree", "add", "--quiet", "--detach", str(copy), "main")
        command[2] = str(copy)
        staged = fixture_git(copy, "ls-files", "--stage")
        subprocess.run(command, env=isolated, capture_output=True, check=True)
        require(not fixture_git(copy, "status", "--porcelain"), "A preview modified the checkout.")
        for _ in range(2):
            subprocess.run([*command, "--apply"], env=isolated, capture_output=True, check=True)
        require(staged == fixture_git(copy, "ls-files", "--stage"), "Checkout return changed the index.")
        require((copy / "window.py").read_text() == f"def tail(rows, count):\n    {new}\n", "Wrong returned function.")
        require((copy / "test_empty.py").read_text() == added["test_empty.py"], "Wrong returned tests.")
        print("Checkout return rejected drift, previewed without writes and applied idempotently.")


def check_before_edits(api: int, deadline: float) -> None:
    directory = "services/rates"
    filename = f"{directory}/rates.py"
    code = "def shipping_fee(subtotal):\n    return 0 if subtotal > 50 else 5\n"
    request = {
        "name": "parcels", "trusted": True,
        "files": [
            {"path": filename, "content": code},
            # The root smoke test alone would mask a misdirected check.
            {"path": "test_health.py", "content": "def test_health():\n    assert True\n"},
            {"path": f"{directory}/pytest.ini", "content": "[pytest]\npython_files = scenario_*.py\n"},
            {"path": f"{directory}/scenario_rates.py", "content": (
                "from rates import shipping_fee\nimport pytest\n\n"
                "@pytest.mark.parametrize('total, fee', [(1, 5), (49, 5), (50, 0), (51, 0)])\n"
                "def test_fee(total, fee):\n    assert shipping_fee(total) == fee\n"
            )},
        ],
    }
    imported = call(api, "/local/import", body=request, method="POST", expected=(201,))
    prompt = {
        "title": "Grant free shipping at the $50 threshold", "request_id": str(uuid4()),
        "repository_id": imported["repository_id"], "auto_plan": True,
        "prompt": "The checkout still charges $5 to ship a $50 basket. Charge $5 below $50 and zero at or above $50. "
                  "Keep all other shipping behavior. Run the shipping tests with pytest.",
    }
    task = call(api, "/prompts", body=prompt, method="POST", expected=(202,))
    issue = task["issue"]["id"]
    initial = call(api, f"/workspace/tasks/{issue}")
    plan = initial["task"]["plan_id"]
    endpoint = f"/local/original/{plan}"
    check = call(api, endpoint)
    require(check["available"] and not check["result"] and check["working_directory"] == directory
            and check["command"] == "python -m pytest", "Missing original command or project directory.")
    call(api, endpoint, body={"scope_hash": "0" * 64}, method="POST", expected=(409,))
    body = {"scope_hash": check["scope_hash"]}
    call(api, endpoint, body={**body, "command": "npm test"}, method="POST", expected=(422,))
    jobs = {call(api, endpoint, body=body, method="POST", expected=(202,))["result"]["job_id"] for _ in range(2)}
    require(len(jobs) == 1, "Duplicate source check.")
    while time.monotonic() < deadline:
        status = call(api, endpoint)["result"]["status"]
        if status not in {"queued", "running"}:
            require(status == "failed", f"Expected one failed original test, got {status}.")
            break
        time.sleep(0.4)
    else:
        raise RuntimeError("The original check timed out.")
    after = call(api, f"/workspace/tasks/{issue}")
    require(after["task"]["status"] == "needs_edits" and after["task"]["state"] == "WAIT_FOR_APPROVAL"
            and after["issue"]["plan"]["approval_status"] == "waiting", "The original check changed the task.")
    require(not call(api, "/runs/" + initial["task"]["run_id"] + "/review")["checks"], "Found unapproved validation.")
    editor = call(api, f"/plans/{plan}/editor")
    old, new = "subtotal > 50", "subtotal >= 50"
    call(api, f"/plans/{plan}/edits", method="POST", expected=(201,), body={
        "index_id": editor["index_id"], "request_id": str(uuid4()), "proposal": {
            "title": prompt["title"], "command": "pytest", "files": [{"path": filename, "content": code.replace(old, new)}],
        },
    })
    call(api, endpoint, body=body, method="POST", expected=(409,))
    original_run = initial["task"]["run_id"]
    history = call(api, endpoint + "?recorded_run=" + original_run)
    require(history["available"] and history["result"]["job_id"] in jobs, "Lost the earlier original test.")
    require(not call(api, endpoint + "?recorded_run=" + str(uuid4()))["available"], "Result attributed to a different run.")
    call(api, endpoint + "?recorded_run=" + original_run, body=body, method="POST", expected=(409,))
    check_task(api, issue, filename, old, new, deadline, directory=directory, original_job=jobs.pop())


def run_version(api: int, detail: str, deadline: float) -> tuple[dict, dict]:
    task = call(api, detail)["task"]
    require(task["status"] == "approval", "The change skipped human review.")
    run = task["run_id"]
    call(api, f"/plans/{task['plan_id']}/approve", method="POST", expected=(202,))
    call(api, f"/runs/{run}/execute", method="POST", expected=(202,))
    while time.monotonic() < deadline:
        task = call(api, detail)["task"]
        if task["status"] not in {"running", "queued", "ready"}:
            return task, call(api, f"/runs/{run}/review")
        time.sleep(0.3)
    raise RuntimeError("The approved checks did not finish in time.")


def check_empty_suite(api: int, deadline: float) -> None:
    """An exit code of zero cannot substitute for the missing test."""
    scripts = {"pretest": "echo setup", "test": "node --test", "posttest": "echo finished"}
    name, test = "web/retry.cjs", "web/retry.test.cjs"
    content = "exports.retry = code => code >= 500 || code === 429;\n"
    proposed = {"title": "Retry after a 429 response", "command": "npm test",
                "files": [{"path": name, "content": content}]}
    payload = {
        "name": "retries", "trusted": True, "request_id": str(uuid4()),
        "files": [
            {"path": "package.json", "content": '{"scripts":{"test":"echo wrong directory"}}'},
            {"path": "web/package.json", "content": json.dumps({"scripts": {**scripts, "other": "echo unrelated"}})},
            {"path": name, "content": "exports.retry = code => code >= 500;\n"},
        ],
        "proposal": proposed,
    }
    issue = call(api, "/local/import", body=payload, method="POST", expected=(201,))["issue_id"]
    detail = "/workspace/tasks/" + issue
    run = call(api, detail)["task"]["run_id"]
    preview = call(api, f"/runs/{run}/review")["patch"]
    require(preview["package"] == {"path": "web/package.json", "state": "ready", "changed": False, "scripts": scripts},
            "The approval did not show the exact nested scripts.")
    task, result = run_version(api, detail, deadline)
    check, = result["checks"]
    require(task["status"] == "blocked" and task["failure_stage"] == "checks" and not result["pr"]
            and result["validation"]["status"] == "incomplete" and check["status"] == "blocked"
            and check["summary"].startswith("No tests found"), "An empty test run became passing evidence.")
    log = call(api, f"/runs/{run}/artifacts/{check['artifact_id']}")
    require("# tests 0" in log["stdout"] and "finished" in log["stdout"], "The npm lifecycle log is incomplete.")
    plan = f"/plans/{task['plan_id']}"
    editor = call(api, f"{plan}/editor?from_run={run}&patch_hash={result['patch']['patch_hash']}")
    require(editor["edits"][name] == content, "The check failure lost the edit.")
    assertion = ("const test = require('node:test'), assert = require('node:assert/strict');\n"
                 "test('rate limited', () => assert.equal(require('./retry.cjs').retry(429), true));\n")
    proposed["files"].append({"path": test, "content": assertion})
    proposed["added_paths"] = [test]
    call(api, plan + "/edits", method="POST", expected=(201,), body={
        "index_id": editor["index_id"], "request_id": str(uuid4()), "proposal": proposed,
    })
    task, result = run_version(api, detail, deadline)
    run = task["run_id"]
    require(task["status"] == "local_review" and result["validation"]["passed"] == 1
            and result["checks"][0]["regression_tests"] == [test], "The new test did not run.")
    compare_check(api, run, result, "blocked", deadline)
    compare_check(api, run, call(api, f"/runs/{run}/review"), "failed", deadline, [test], expected_output="# fail 1")
    print("Empty npm suite stopped. Adding the regression test isolated the bug on the original and passed on the patch.")


def check_mixed(api: int, deadline: float) -> None:
    """A green JavaScript suite must not hide a broken Python edit."""
    with tempfile.TemporaryDirectory(prefix="repopilot-mixed-") as folder:
        root = Path(folder, "mixed-project")
        root.mkdir()
        fixture_git(root, "init", "-q", "--initial-branch=main")
        quote = root / "quote.py"
        site = root / "site.test.cjs"
        quote.write_text("def quote(count):\n    return count * 3\n")
        (root / "test_quote.py").write_text("from quote import quote\n\ndef test_bulk():\n    assert quote(10) == 30\n")
        (root / "package.json").write_text('{"scripts":{"test":"node --test"}}')
        site.write_text("const test = require('node:test');\nconst assert = require('node:assert/strict');\n")
        fixture_git(root, "add", ".")
        fixture_git(root, "commit", "-qm", "Original code")
        quote.write_text("def quote(count):\n    return count * 4\n")
        with site.open("a") as changes:
            changes.write("test('render site', () => assert.equal('Site'.toLowerCase(), 'site'));\n")
        export = Path(folder, "export.json")
        subprocess.run([
            sys.executable, str(Path(__file__).with_name("repopilot.py")), str(root), "--review",
            "--title", "Check pricing and site labels", "--output", str(export),
        ], env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")}, capture_output=True, check=True)
        payload = json.loads(export.read_text())

    payload["trusted"] = True
    proposal = payload["proposal"]
    require(proposal["command"] == "pytest" and proposal["additional_commands"] == ["npm test"],
            "The mixed change needs both test suites.")
    issue = call(api, "/local/import", body=payload, method="POST", expected=(201,))["issue_id"]
    detail = "/workspace/tasks/" + issue

    task, failed = run_version(api, detail, deadline)
    require(task["status"] == "blocked" and failed["validation"]["status"] == "failed"
            and failed["pending_commands"] == ["npm test"] and not failed["pr"], "Failure hid an unrun command.")
    agent_checks = call(api, f"/integrations/tasks/{issue}/checks")
    require(agent_checks["pending_commands"] == ["npm test"] and agent_checks["validation"] == "failed",
            "Coding tools did not receive the failed check and missing commands separately.")
    check, = failed["checks"]
    log = call(api, f"/runs/{task['run_id']}/artifacts/{check['artifact_id']}")
    require(check["command"] == "python -m pytest" and "assert 40 == 30" in log["stdout"], "Wrong failure.")
    plan = f"/plans/{task['plan_id']}"
    editor = call(api, f"{plan}/editor?from_run={task['run_id']}&patch_hash={failed['patch']['patch_hash']}")
    fixed = {**editor["edits"], "quote.py": "def quote(count):\n    return 3 * count\n"}
    revision = {
        "index_id": editor["index_id"], "request_id": str(uuid4()), "proposal": {
            "title": "Fix prices and keep the site check", "command": "pytest", "additional_commands": ["npm test"],
            "files": [{"path": name, "content": content} for name, content in fixed.items()],
        },
    }
    call(api, plan + "/edits", method="POST", body=revision, expected=(201,))
    altered = {**revision, "proposal": {**revision["proposal"], "additional_commands": []}}
    call(api, plan + "/edits", method="POST", body=altered, expected=(409,))
    task, result = run_version(api, detail, deadline)
    require(task["status"] == "local_review" and not result["pending_commands"]
            and result["validation"]["passed"] == 2 and result["scan"]["status"] == "passed",
            "Repair did not run both commands against the patch.")
    checks = {c["command"]: c for c in result["checks"] if c["current"]}
    require(set(checks) == {"python -m pytest", "npm test"}, "Missing evidence for one of the languages.")
    require(not checks["python -m pytest"]["regression_tests"]
            and checks["npm test"]["regression_tests"] == ["site.test.cjs"], "Regression suite mismatch.")
    patch = result["patch"]
    wrong_id = checks["python -m pytest"]["id"]
    call(api, f"/runs/{task['run_id']}/checks/{wrong_id}/compare", method="POST", expected=(409,),
         body={"patch_hash": patch["patch_hash"], "test_paths": ["site.test.cjs"]})
    require(patch["verified"] and patch["patch_hash"] != failed["patch"]["patch_hash"], "Expected a changed patch.")
    review = f"/runs/{task['run_id']}/review"
    for path in fixed:
        call(api, review, method="PATCH", body={"patch_hash": patch["patch_hash"], "viewed": True, "path": path})
    call(api, review, method="PATCH", body={"patch_hash": patch["patch_hash"], "finish": True})
    print("Mixed project passed. Failure stopped the suite. Repair ran Python and Node before review.")


def workflows(api: int, deadline: float) -> None:
    workspace = call(api, "/workspace")
    runtime = workspace["runtime"]
    require(
        workspace["user"]["mode"] == "local-dev-header-auth" and runtime["environment"] == "local"
        and runtime["provider"] == "mock" and runtime["sandbox"] == "remote"
        and runtime["queue_enabled"] and not runtime["local_blocker"] and runtime["github_writes"] is False,
        "Use a disposable local stack with mock models, an isolated runner and GitHub writes disabled.",
    )
    sample = call(api, "/local/sample", method="POST", expected=(201,))
    prompt = {key: sample[key] for key in ("repository_id", "title", "prompt")}
    prompt.update(request_id=str(uuid4()), auto_plan=True)
    task = call(api, "/prompts", body=prompt, method="POST", expected=(202,))
    retry = call(api, "/prompts", body=prompt, method="POST", expected=(202,))
    require(task["run"]["id"] == retry["run"]["id"] and retry["status"] == "existing",
            "A repeated request created a second run.")
    timeline = call(api, "/workspace/runs/" + task["run"]["id"])
    require(not timeline["models"] and timeline["total_tokens"] == 0, "Local triage reported a model call.")
    check_task(api, task["issue"]["id"], "pagination.py", "total // size + 1", "(total + size - 1) // size", deadline, origin="exact")

    main = "exports.retry = (code) => code >= 500;\n"
    old, new = "code >= 500", "code === 429 || code >= 500"
    manifest = {
        "name": "retry-policy", "trusted": True, "request_id": str(uuid4()),
        "files": [
            {"path": "pyproject.toml", "content": "[project]\nname = 'other'\n"},
            {"path": "apps/client/package.json", "content": json.dumps({"scripts": {"test": "node retry.test.cjs"}})},
            {"path": "apps/client/retry.cjs", "content": main},
            {"path": "apps/client/retry.test.cjs", "content": (
                "const { retry } = require('./retry.cjs');\nconst assert = require('node:assert/strict');\n"
                "for (const code of [429, 500, 503]) assert.equal(retry(code), true);\n"
                "for (const code of [200, 400, 404]) assert.equal(retry(code), false);\n"
            )},
        ],
        "proposal": {
            "title": "Retry rate-limited requests", "command": "npm test",
            "files": [{"path": "apps/client/retry.cjs", "content": main.replace(old, new)}],
        },
    }
    result = call(api, "/local/import", body=manifest, method="POST", expected=(201,))
    check_task(api, result["issue_id"], "apps/client/retry.cjs", old, new, deadline, directory="apps/client")
    check_committed_branch(api, deadline)
    check_before_edits(api, deadline)
    check_mixed(api, deadline)
    check_empty_suite(api, deadline)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", type=port, default=8000)
    parser.add_argument("--web", type=port, default=3001)
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--exercise", action="store_true", help="Run six synthetic workflows in a disposable local workspace.")
    args = parser.parse_args()
    start = time.monotonic()
    try:
        startup(args.api, args.web, start + args.timeout)
        if args.exercise:
            workflows(args.api, time.monotonic() + args.timeout)
            print(f"Local workflows passed in {time.monotonic() - start:.1f}s.")
    except (RuntimeError, ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError,
            zipfile.BadZipFile, http.client.HTTPException) as exc:
        print(f"RepoPilot check failed. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
