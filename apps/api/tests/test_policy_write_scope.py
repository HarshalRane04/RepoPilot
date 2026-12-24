"""The planner can list test paths separately from other files it will modify."""

from repopilot_contracts import ImplementationPlan, PolicyDecisionType
from repopilot_policy_engine import PolicyEngine


def evaluate(files: list[str], tests: list[str]):
    plan = ImplementationPlan(
        plan_id="plan", issue_id="issue", rollback_plan="Discard the branch.",
        files_to_modify=files, tests_to_add=tests, commands_to_run=["pytest"],
    )
    return PolicyEngine().evaluate_plan(plan)


def test_sensitive_path_listed_only_in_tests_requires_review():
    decision = evaluate(["src/util.py"], ["src/auth/test_login.py"])
    assert decision.decision == PolicyDecisionType.ESCALATE
    assert decision.blocked_patterns == ["src/auth/test_login.py"]


def test_threshold_includes_new_test_files():
    decision = evaluate([f"src/module_{n}.py" for n in range(5)], ["tests/test_util.py"])
    assert decision.decision == PolicyDecisionType.ESCALATE


def test_file_in_both_lists_counts_once():
    test = "tests/test_util.py"
    decision = evaluate([f"src/module_{n}.py" for n in range(4)] + [test], [test])
    assert decision.decision == PolicyDecisionType.ALLOW
