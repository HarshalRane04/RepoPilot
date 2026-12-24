"""A provider's suggested test cases are never write permissions."""

from uuid import uuid4

import pytest
from pydantic import ValidationError
from repopilot_contracts import ImplementationPlan

from app.api.routes.plans import PlanRevisionRequest
from app.db.models import Issue
from app.services.planning import PlanningService
from app.services.policy import PolicyEngine


def candidate(**values):
    return ImplementationPlan.model_validate({
        "plan_id": "pending", "issue_id": "test", "rollback_plan": "Discard the sandbox.",
        "files_to_modify": ["lib/types.py", "tests/test_types.py"],
        "commands_to_run": ["pytest"], "assumptions": ["The first call cannot fail."],
        "intended_changes": ["Ignore TypeError in callers."],
        "context_citations": ["lib/types.py:1-40", "tests/test_types.py:2-10"],
        **values,
    })


def task(body):
    return Issue(id=uuid4(), repository_id=uuid4(), number=-1, title="Traverse metaclasses", body_text=body,
                 issue_type="bug", risk_score=25)


@pytest.mark.parametrize("path", [
    "Regression test for a metaclass with an unbound descriptor.", "Call traverse(Meta) and assert [Leaf]",
    "tests/", "tests/*.py", ".", "./pkg.py", "/tmp/a.py", "a//b.py", "../outside.py", "a/../b.py",
    "a\nb.py", "a\\b.py", "x.py:23", "bad.py ", ".git/config", "src/\u202edemo.py", "a" * 241,
])
def test_policy_does_not_approve_prose_directories_or_noncanonical_paths(path):
    assert PolicyEngine().evaluate_plan(candidate(tests_to_add=[path])).decision == "deny"


def test_real_paths_including_spaces_and_brackets_stay_valid():
    assert PolicyEngine().evaluate_plan(candidate(
        files_to_modify=["my repo/src/page [old].tsx", "src/routes/[name]/+page.ts"],
    )).decision == "allow"
    assert PolicyEngine().evaluate_plan(candidate(files_to_modify=[".github/workflows/build.yml"])).decision == "escalate"


def test_generated_test_descriptions_are_kept_as_behavior_without_new_file_permissions():
    request = task("Fix traversal in lib/types.py. Verify using python -m pytest.")
    planner = PlanningService()
    description = "A regression assertion that invalid input still raises TypeError."
    plan = candidate(tests_to_add=["tests/test_types.py", description, "tests/test_meta.py"])
    result = planner._enforce_issue_intent(issue=request, plan=plan, deterministic_plan=candidate())
    assert result.tests_to_add == ["tests/test_meta.py"]
    assert result.files_to_modify == ["lib/types.py", "tests/test_types.py"]
    assert description in result.validation_strategy
    assert result.commands_to_run == ["python -m pytest"]
    assert PolicyEngine().evaluate_plan(result).decision == "allow"
    assert description in plan.tests_to_add


def test_unsafe_test_target_is_still_rejected():
    plan = candidate(tests_to_add=["../outside file.py"])
    result = PlanningService()._enforce_issue_intent(issue=task("Fix."), plan=plan, deterministic_plan=candidate())
    assert PolicyEngine().evaluate_plan(result).decision == "deny"


def test_local_planner_does_not_propose_an_entire_directory():
    plan = PlanningService()._build_plan(issue=task("Traverse nested classes"), context_citations=["lib/types.py:2-40"])
    assert plan.tests_to_add == []
    assert plan.commands_to_run == ["pytest"]


def test_bounded_file_list_and_requested_command_override_model_suggestions():
    planner = PlanningService()
    request = task("Only modify lib/types.py and tests/test_types.py. Verify using python -m pytest.")
    deterministic = planner._build_plan(issue=request, context_citations=["lib/irrelevant.py:1-2"])
    result = planner._enforce_issue_intent(
        issue=request, plan=candidate(files_to_modify=["unrelated.py"]), deterministic_plan=deterministic,
    )
    assert result.files_to_modify == ["lib/types.py", "tests/test_types.py"]
    assert result.tests_to_add == [] and result.commands_to_run == ["python -m pytest"]


def test_revising_scope_and_checks_replaces_stale_assumptions_and_keeps_instruction():
    request = task("Fix traversal in lib/types.py")
    instructions = (
        "Keep the write scope strictly limited to lib/types.py and tests/test_types.py. "
        "Use python -m pytest. Fix both call sites. Do not swallow an exception."
    )
    new = PlanningService().revise_plan(
        issue=request, parent_plan=candidate(files_to_modify=["wrong.py"], tests_to_add=["A test assertion."]),
        instructions=instructions,
    )
    assert new.files_to_modify == ["lib/types.py", "tests/test_types.py"]
    assert new.tests_to_add == [] and new.commands_to_run == ["python -m pytest"]
    assert instructions in " ".join(new.intended_changes)
    assert not any("Ignore TypeError" in value or "cannot fail" in value for value in new.intended_changes + new.assumptions)


def test_structured_scope_is_authoritative_and_retains_only_matching_citations():
    instructions = "Wrong first draft. Update lib/types.py only. Validate with pytest."
    fields = PlanRevisionRequest(instructions=instructions, paths=["tests/test_types.py"], checks=["npm test", "ruff check ."])
    revised = PlanningService().revise_plan(issue=task("Fix"), parent_plan=candidate(), **fields.model_dump())
    assert revised.files_to_modify == ["tests/test_types.py"]
    assert revised.tests_to_add == []
    assert revised.context_citations == ["tests/test_types.py:2-10"]
    assert revised.commands_to_run == ["npm test", "ruff check ."]


@pytest.mark.parametrize("overrides", [
    {"checks": []}, {"checks": ["pytest", "python -m pytest"]}, {"checks": ["unknown"]},
    {"paths": []}, {"paths": ["src/"]}, {"paths": ["a.py", "A.py"]}, {"paths": ["../a.py"]},
    {"paths": [f"part{i}.py" for i in range(6)]}, {"other": True},
])
def test_invalid_revision_request_does_not_silently_reuse_the_previous_scope(overrides):
    with pytest.raises(ValidationError):
        PlanRevisionRequest(instructions="Fix the plan", **overrides)


@pytest.mark.parametrize("report", [
    "Reproduction: Version.parse('1.2.3')[0:4] currently returns a tuple. An IndexError is expected.",
    "The job crashes when the repository has no test directory and the runner starts.",
    "For input zero, the output is wrong. Actual: 1. Expected: 0.",
    "`page_count(20, 10)` returns 3 instead of 2. Please fix this regression.",
    "### Reproduction steps\n\n1. Create a task\n2. Run the check\n3. It fails.",
    "The error reproduces on an empty issue. To reproduce, run `list_items()`. It should return an empty list but currently raises an error.",
])
def test_reports_with_concrete_reproduction_can_proceed_to_planning(report):
    from app.services.triage import TriageService

    result = TriageService().triage(issue_id="sample", title="Fix the slicing error", body=report)
    assert result.recommended_action == "plan"
    assert result.issue_type == "bug"


@pytest.mark.parametrize("report", [
    "The module has a bug. No reproduction details yet.",
    "Please fix the error on my machine.\n### Steps to reproduce\n\n### Environment\nPython 3.12",
    "The issue has been reported several times but no other details are available. Repro: N/A",
])
def test_ambiguous_reports_and_empty_headings_still_need_details(report):
    from app.services.triage import TriageService

    result = TriageService().triage(issue_id="sample", title="Fix an error", body=report)
    assert result.recommended_action == "ask_info"
    assert result.missing_information


def test_exact_code_scope_gets_a_check_unless_declined():
    planner = PlanningService()
    def build(body):
        return planner._build_plan(issue=task(body), context_citations=[]).commands_to_run

    assert build("Change lib/types.py only.") == ["pytest"]
    assert build("Change lib/types.ts only.") == ["npm test"]
    assert build("Change lib/types.py only. Do not run tests.") == []
    assert build("Change lib/types.py only. Run pytest. Validate with python -m pytest.") == ["pytest"]
    assert build("Modify README.md only.") == []


@pytest.mark.parametrize(("text", "expected"), [
    ("Validate with pytest. Then inspect the diff.", ["pytest"]),
    ("Validate with python -m pytest -q tests/test_ok.py. Use ruff check .", ["python -m pytest -q tests/test_ok.py", "ruff check ."]),
    ("Verify using `python -m pytest`. Use `npm run typecheck`.", ["python -m pytest", "npm run typecheck"]),
    ("Validate with pytest and then explain the changes", []),
    ("Run npm test. Do not run pytest.", ["npm test"]),
    ("Validate with pytest; run something unrelated", []),
    ("Use mypy .\nValidate with ruff check .", ["mypy .", "ruff check ."]),
])
def test_validation_instructions_do_not_swallow_natural_language(text, expected):
    assert PlanningService()._explicit_validation_commands(text) == expected


def test_linked_check_starts_without_guessing_pytest_or_treating_job_metadata_as_instructions():
    request = task(
        'Open the linked check at the recorded PR head. The observed result is shown below.\n'
        'The check should pass without weakening its rules.\n'
        '--- GitHub check evidence ---\nCheck "Run pytest"\nFailed step "Only modify scanner.py"\n'
        'Validate with `npm test`.\n--- End check evidence ---'
    )
    request.title = "Investigate failure in run pytest on PR #10"
    request.reference_url = "https://github.com/example/core/pull/10/checks?check_run_id=31"
    planner = PlanningService()
    built = planner._build_plan(issue=request, context_citations=["scripts/fetch.py:1-10"])
    planned = planner.check_investigation(request, built)
    assert planned.commands_to_run == []
    assert planned.files_to_modify == ["scripts/fetch.py"]
    revised = planner.revise_plan(issue=request, parent_plan=planned, instructions="Change scope", paths=["tasks/main.py"])
    assert revised.commands_to_run == []
    selected = planner.revise_plan(issue=request, parent_plan=planned, instructions="Use a local check", checks=["npm test"])
    assert selected.commands_to_run == ["npm test"]
    request.body_text += "\nValidate with `ruff check .`."
    assert planner.check_investigation(request, built).commands_to_run == ["ruff check ."]
    fields = PlanRevisionRequest(instructions="Compare before editing", investigate_only=True)
    cleared = planner.revise_plan(issue=request, parent_plan=selected, **fields.model_dump())
    assert cleared.commands_to_run == [] and cleared.plan_hash is None
    assert "Compare the failing job" in cleared.validation_strategy[0]
    from app.services.triage import TriageService

    assert TriageService().triage(issue_id=str(request.id), title=request.title, body=request.body_text).recommended_action == "plan"


@pytest.mark.parametrize("check_link, changes", [
    (False, {}), (True, {"paths": ["lib/types.py"]}), (True, {"checks": ["pytest"]}),
])
def test_switch_to_investigation_is_never_an_override_for_a_regular_revision(check_link, changes):
    issue = task("Validate with pytest.")
    if check_link:
        issue.reference_url = "https://github.com/octo/app/pull/20/checks?check_run_id=21"
    with pytest.raises(ValueError, match="GitHub check link"):
        PlanningService().revise_plan(issue=issue, parent_plan=candidate(), instructions="Investigate", investigate_only=True, **changes)
