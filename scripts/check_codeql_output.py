"""Distinguish local CodeQL output from GitHub's processing of the upload."""

import json
import sys
from pathlib import Path


def codeql_counts(directory: Path) -> tuple[int, int]:
    """Check the report shape and count rules and raw results without printing source data."""
    rules = results = 0
    for path in directory.glob("*.sarif"):
        report = json.loads(path.read_bytes())
        if report.get("version") != "2.1.0" or not report.get("runs"):
            raise ValueError("Expected a SARIF 2.1.0 report with at least one run.")
        for run in report["runs"]:
            tool = run["tool"]
            driver = tool["driver"]
            if driver["name"] != "CodeQL" or not isinstance(run.get("results"), list):
                raise ValueError("Expected CodeQL results.")
            if any(invocation.get("executionSuccessful") is False for invocation in run.get("invocations", [])):
                raise ValueError("CodeQL reported an unsuccessful invocation.")
            count = sum(len(component.get("rules", [])) for component in [driver, *tool.get("extensions", [])])
            if not count:
                raise ValueError("CodeQL did not report any rules.")
            rules += count
            results += len(run["results"])
    if not rules:
        raise ValueError("No CodeQL SARIF file was produced.")
    return rules, results


if __name__ == "__main__":
    if len(sys.argv) != 2 or not sys.argv[1]:
        sys.exit("CodeQL did not return an output directory.")
    rule_count, result_count = codeql_counts(Path(sys.argv[1]))
    noun = "result" if result_count == 1 else "results"
    print(f"Local CodeQL output contains {rule_count} rules and {result_count} raw {noun}. "
          "See the code scanning check for new alerts after GitHub processes the upload.")
