"""Distinguish successful commands from test runners reporting no runnable tests."""

import re

from repopilot_contracts import SandboxCommandResult, ValidationStatus

_NO_TESTS = "No tests found. Include the test files and check discovery in the selected directory."
_SKIPPED = "No tests ran. Enable a skipped test or add a runnable case before reviewing this patch."
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_NODE_TAP = re.compile(
    r"^# tests (\d{1,9})\n# suites \d+\n# pass 0\n# fail 0\n# cancelled 0\n"
    r"# skipped (\d{1,9})\n# todo (\d{1,9})\n# duration_ms [\d.]+$",
)
_PYTEST = re.compile(r"(.+) in [\d.]+s(?: \([\d:]+\))?")
_POSTTEST = re.compile(r"\n\n> (?:\S+@\S* )?posttest(?: [^\n]*)?\n> [^\n]*\n")
_NODE_EMPTY = re.compile(r"No test(?:s| files) found, exiting with code 0", re.IGNORECASE)


def _empty_summary(command: str, output: str) -> str | None:
    tail = _ANSI.sub("", output[-4000:]).replace("\r\n", "\n").strip()
    if not tail:
        return None
    last = tail.rsplit("\n", 1)[-1].strip(" =")
    if command in {"npm test", "npm run test", "pnpm test"}:
        # npm may print a separate lifecycle script after the actual test.
        # Inspect the test's terminal summary, not unrelated posttest output.
        boundary = list(_POSTTEST.finditer(tail))
        if boundary:
            tail = tail[:boundary[-1].start()].rstrip()
            last = tail.rsplit("\n", 1)[-1]
        if _NODE_EMPTY.fullmatch(last):
            return _NO_TESTS
        footer = _NODE_TAP.fullmatch("\n".join(tail.splitlines()[-8:]))
        if footer:
            tests, skipped, todo = map(int, footer.groups())
            if tests == skipped + todo:
                return _SKIPPED if tests else _NO_TESTS
    elif summary := _PYTEST.fullmatch(last):
        counts = summary.group(1).split(", ")
        if counts[0] == "no tests ran":
            return _NO_TESTS
        if re.fullmatch(r"[1-9]\d* skipped", counts[0]) and all(
            re.fullmatch(r"\d+ (?:warnings?|deselected)", item) for item in counts[1:]
        ):
            return _SKIPPED
    return None


def qualify_test_result(result: SandboxCommandResult) -> SandboxCommandResult:
    """Keep raw output and the exit code. Never upgrade a failure or infer coverage."""
    if result.status not in {ValidationStatus.PASSED, ValidationStatus.FAILED}:
        return result
    command = " ".join(result.command.split())
    pytest = re.match(r"^(?:python3? -m )?pytest(?: |$)", command)
    if pytest and result.exit_code == 5:
        reason = _NO_TESTS
    elif (pytest or command in {"npm test", "npm run test", "pnpm test"}) and (
        result.status == ValidationStatus.PASSED and result.exit_code == 0
    ):
        reason = _empty_summary(command, result.stdout) or _empty_summary(command, result.stderr)
    else:
        return result
    if not reason:
        return result
    return result.model_copy(update={"status": ValidationStatus.BLOCKED, "blocked_reason": reason})
