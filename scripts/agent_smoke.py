#!/usr/bin/env python3
"""Run a scripted provider contract on a disposable Compose stack with real validation."""

import argparse
import time
from uuid import uuid4

from workspace_smoke import call, compare_check, port, require, verify_download


def fix_failed_patch(api: int, row: dict, review: dict) -> None:
    """Recover the verified failed edit, correct it and run without another provider call."""
    patch = review["patch"]
    path = "/plans/" + row["plan_id"]
    editor = f"{path}/editor?from_run={row['run_id']}&patch_hash="
    call(api, editor + "0" * 64, expected=(409,))
    source = call(api, editor + patch["patch_hash"])
    failed = source["edits"]["pagination.py"]
    require("total - size" in failed and source["patch_hash"] == patch["patch_hash"], "Wrong failed source.")
    corrected = failed.replace("total - size", "(total + size - 1) // size")
    revision = {
        "index_id": source["index_id"], "request_id": str(uuid4()), "proposal": {
            "title": "Repair empty and full pages", "command": "python -m pytest",
            "files": [{"path": "pagination.py", "content": corrected}],
        },
    }
    created = call(api, path + "/edits", method="POST", body=revision, expected=(201,))
    require(created == call(api, path + "/edits", method="POST", body=revision, expected=(201,)), "Duplicate edit.")
    detail = "/workspace/tasks/" + row["id"]
    task = call(api, detail)
    run = task["task"]["run_id"]
    require(run != row["run_id"] and len(task["history"]) == 2, "Attempt history lost.")
    require(task["task"]["status"] == "approval", "Repair skipped approval.")
    call(api, f"/plans/{created['plan_id']}/approve", method="POST", expected=(202,))
    call(api, f"/runs/{run}/execute", method="POST", expected=(202,))
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        current = call(api, detail)["task"]
        if current["status"] not in {"running", "queued"}:
            break
        time.sleep(0.25)
    require(current["status"] == "local_review", "Correction did not produce a local review.")
    result = call(api, f"/runs/{run}/review")
    require(result["patch"]["patch_hash"] != patch["patch_hash"], "Reused a failed patch.")
    for key in ("validation", "scan"):
        require(result[key]["status"] == "passed" and result[key]["patch_hash"] == result["patch"]["patch_hash"],
                f"Correction missing {key}.")
    require(not call(api, f"/workspace/runs/{run}")["models"], "Replay contacted a model.")
    original = call(api, f"/runs/{row['run_id']}/review")
    require(original["validation"]["status"] == "failed" and original["patch"] == patch, "Failed evidence changed.")
    print("Failed patch repaired with fresh validation, no provider call and original evidence preserved.")


def check_investigation(api: int, repo: str) -> None:
    """A job name is never a command, even with a model configured."""
    report = {
        "repository_id": repo, "request_id": str(uuid4()), "auto_plan": True,
        "title": "Investigate scanner failure on PR #22",
        "reference_url": "https://github.com/example/project/pull/22/checks?check_run_id=9",
        "prompt": (
            "Open the linked job. The observed result is a failure. The check should pass.\n"
            '--- GitHub check evidence ---\nCheck "Run pytest"\n--- End check evidence ---'
        ),
    }
    task = call(api, "/prompts", method="POST", expected=(202,), body=report)
    detail = "/workspace/tasks/" + task["issue"]["id"]
    row = call(api, detail)["task"]
    require(row["status"] == "investigating" and row["total_tokens"] == 0, "Unexpected cost or inferred command.")
    path = "/plans/" + row["plan_id"]
    run = row["run_id"]
    call(api, path + "/approve", method="POST", expected=(409,))
    finding = {"run": run, "snapshot": row["source_ref"], "outcome": "both", "notes": "Both copies failed the same check."}
    saved = call(api, path + "/finding", method="POST", body=finding)
    require(saved == call(api, path + "/finding", method="POST", body=finding), "Duplicate finding.")
    call(api, path + "/finding", method="POST", body={**finding, "outcome": "head"}, expected=(409,))
    call(api, path + "/approve", method="POST", expected=(409,))
    call(api, f"/runs/{run}/execute", method="POST", expected=(409,))
    final = call(api, detail)
    require(final["task"]["status"] == "investigated" and not final["task"]["dispatch"], "Finding queued work.")
    require(final["issue"]["plan"]["plan"]["check_finding"]["notes"] == finding["notes"], "Finding was lost.")
    print("GitHub check investigation completed locally with no model calls, approval or execution.")


def exercise(api: int) -> None:
    require(call(api, "/_test/transport") == {"transport": "scripted-agent-flow"}, "Missing test transport.")
    require(call(api, "/ready")["status"] == "ready", "Expected a ready API.")
    project = call(api, "/local/sample", method="POST", expected=(201,))
    repo = project["repository_id"]
    check_investigation(api, repo)
    for case in ["success", "outside scope", "bad change", "delayed", "simulated outage"]:
        outage = case == "simulated outage"
        scope = "Update pagination.py." if case == "success" else "Only modify pagination.py."
        expected = ["triage", *(["planning"] if case == "success" else []), "implementation_agent"]
        if case == "bad change":
            expected.append("implementation_agent")  # Retry against the actual failed edit.
        task = call(api, "/prompts", method="POST", expected=(503,) if outage else (202,), body={
            "repository_id": repo, "request_id": str(uuid4()), "auto_plan": True,
            "title": f"Fix page counts for exact page sizes ({case})",
            "prompt": (
                "Steps to reproduce: page_count(20, 10) currently returns 3 instead of 2. "
                f"Remove the extra page. Empty input should give zero. {scope} Validate with pytest."
            ),
        })
        if outage:
            require("access denied" in task["detail"] and "private fixture" not in str(task), "Unsafe provider error.")
            print(f"{case} passed")
            continue
        plan = task["plan"]
        run = task["run"]["id"]
        workflow = f"/workspace/runs/{run}"
        require(plan["plan"]["files_to_modify"] == ["pagination.py"], "Unexpected scope.")
        require(not plan["plan"].get("proposal"), "The scripted implementation must generate its own patch.")
        call(api, "/plans/" + plan["plan_id"] + "/approve", method="POST", expected=(202,))
        call(api, f"/runs/{run}/execute", method="POST", expected=(202,))
        stopped = False
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            row = call(api, "/workspace/tasks/" + task["issue"]["id"])["task"]
            if case == "delayed" and not stopped and row["latest_step"] == "MODEL:implementation_agent":
                call(api, f"/runs/{run}/stop", method="POST", expected=(202,))
                stopped = True
            if row["status"] not in {"running", "queued"}:
                timeline = call(api, workflow)
                if not stopped or len(timeline["models"]) >= len(expected):
                    break
            time.sleep(0.25)
        else:
            raise RuntimeError(f"{case} exceeded its time budget")
        review = call(api, f"/runs/{run}/review")
        calls = [item["agent_name"] for item in timeline["models"]]
        require(calls == expected, f"Unexpected provider steps for {case}: {calls}")
        require(not any(e["status"] == "running" and e["name"].startswith("MODEL:") for e in timeline["events"]),
                "A provider call still appears active.")
        require(not any(e["status"] == "running" and e["name"] == "VALIDATION_STARTED" for e in timeline["events"]),
                "An already finished check still appears active.")
        if case == "success":
            patch = review["patch"]
            require(row["status"] == "local_review" and review["pr"]["local"], "No local review.")
            require(patch["verified"] and patch["origin"] == "captured", "Missing checked patch.")
            require(calls[-1] == "implementation_agent" and len(calls) == 3, "Unexpected provider call count.")
            for key in ("validation", "scan"):
                require(review[key]["status"] == "passed" and review[key]["patch_hash"] == patch["patch_hash"],
                        f"Expected matching {key} evidence.")
            verify_download(api, repo, run, patch, "pagination.py", "total // size + 1", "(total + size - 1) // size")
        else:
            require(not review["pr"], "Blocked/cancelled run created a review.")
            if case == "delayed":
                require(stopped and row["status"] == "cancelled" and row["dispatch"] == "cancelled", "Stop failed.")
                require(timeline["total_tokens"] == 180 * len(expected), "Incorrect post-stop usage.")
                require(not review["patch"], "Cancelled work produced a patch.")
            elif case == "outside scope":
                require(row["status"] == "blocked", "Policy failure was retried.")
                require("not approved" in timeline["events"][-1]["reason"] and not review["patch"], "Scope violation.")
            else:
                require(review["validation"]["status"] == "failed" and row["status"] == "blocked", "Missing failure.")
                require("pytest" in timeline["events"][-1]["reason"], "Retry masked original failure.")
                require(row["failure_stage"] == "checks" and "pytest" in row["blocker"], "No failed command in queue.")
                compare_check(api, run, review, "failed", time.monotonic() + 30)
                fix_failed_patch(api, row, review)
        print(f"{case} passed with {len(calls)} simulated model calls")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api", type=port, required=True)
    exercise(parser.parse_args().api)
