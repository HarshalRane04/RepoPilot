import pytest

from repopilot_contracts import SandboxCommandResult, ValidationStatus
from app.services.suite_outcome import qualify_test_result


def result(command, output, code=0, *, stderr=""):
    return SandboxCommandResult(
        command=command, status=ValidationStatus.FAILED if code else ValidationStatus.PASSED, exit_code=code,
        duration_ms=10, stdout=output, stderr=stderr,
    )


def tap(count=0, skipped=0, todo=0, passed=0):
    return (f"TAP version 13\n1..{count}\n# tests {count}\n# suites 0\n# pass {passed}\n# fail 0\n"
            f"# cancelled 0\n# skipped {skipped}\n# todo {todo}\n# duration_ms 1.25\n")


@pytest.mark.parametrize("command,output,code", [
    ("python -m pytest", "", 5),
    ("pytest tests", "===== no tests ran in 0.01s =====", 0),
    ("python3 -m pytest", "=========== 1 skipped in 0.00s ============\n", 0),
    ("pytest", "\x1b[33m3 skipped, 1 deselected, 2 warnings in 0.42s\x1b[0m", 0),
    ("npm test", "> test\n> node --test\n" + tap(), 0),
    ("npm test", tap() + "\n> posttest\n> echo finished\n\nfinished\n", 0),
    ("npm test", tap() + "\n> web@1.0.1 posttest\n> echo finished\n\nfinished\n", 0),
    ("npm test", tap(3, 2, 1).replace("\n", "\r\n"), 0),
    ("pnpm test", "No tests found, exiting with code 0\n", 0),
    ("npm run test", "No test files found, exiting with code 0\n", 0),
])
def test_empty_suites_provide_no_approval_evidence(command, output, code):
    for item in [result(command, output, code), result(command, "", code, stderr=output)]:
        final = qualify_test_result(item)
        assert final.status == ValidationStatus.BLOCKED and final.blocked_reason.startswith("No tests")
        assert final.stdout == item.stdout and final.stderr == item.stderr and final.exit_code == item.exit_code


@pytest.mark.parametrize("command,output,code", [
    ("python -m pytest", "1 skipped, 2 passed in 0.2s", 0),
    ("pytest", "1 skipped, 2 xfailed in 0.2s", 0),
    ("pytest", "1 skipped in 0.25s\n2 passed in 0.01s", 0),
    ("pytest", "2 failed in 0.1s", 1),
    ("pytest", "no tests ran in 0.1s", 2),
    ("npm test", tap(3, 1, 1, 1), 0),
    ("npm test", tap() + "Subsequent command completed\n", 0),
    ("npm test", "No tests found, exiting with code 0\nSuccessful second suite", 0),
    ("npm test", tap(3, 1), 0),
    ("npm test", "", 0),
    ("npm run typecheck", tap(), 0),
    ("npm run lint", "1 skipped in 0.25s", 5),
    ("mypy .", "", 0),
])
def test_real_failures_other_commands_and_ambiguous_logs_retain_exit_status(command, output, code):
    item = result(command, output, code)
    assert qualify_test_result(item) is item


def test_blocked_runner_is_never_relabelled():
    busy = SandboxCommandResult(command="pytest", status="blocked", duration_ms=0, blocked_reason="Busy")
    assert qualify_test_result(busy) is busy
