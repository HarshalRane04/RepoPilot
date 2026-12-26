"""Replay the five checks shown in the RepoPilot Codex comparison."""
from pathlib import Path
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent


def require(valid, reason):
    if not valid:
        raise RuntimeError(reason)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_check(case, work, details):
    label = case["label"]
    # Keep the intentionally failing suite out of repository-wide test discovery.
    shutil.copyfile(ROOT / "original/gate.py", work / "gate.py")
    shutil.copyfile(ROOT / "original/checks.py", work / "test_gate.py")
    if case["patch"] is not None:
        patch = ROOT / case["patch"]
        require(digest(patch) == case["file_sha256"], "Patch checksum differs")
        # A custom temp root may be inside another Git checkout.
        git_env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        git_env["GIT_CEILING_DIRECTORIES"] = str(work.resolve().parent)
        for flags in (["--check"], []):
            subprocess.run(["git", "apply", *flags, "-"], input=patch.read_bytes(),
                           cwd=work, check=True, env=git_env)
    require(digest(work / "gate.py") == case["gate_sha256"], "Code differs from recording")
    require(digest(work / "test_gate.py") == case["tests_sha256"], "Tests differ from recording")
    env = dict(os.environ, PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS="")
    args = [sys.executable, "-I", "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
            "--tb=short", "--junitxml=results.xml", "test_gate.py"]
    result = subprocess.run(args, env=env, cwd=work, text=True, capture_output=True)
    if details:
        print(result.stdout.rstrip())
    if result.returncode not in (0, 1) or not (work / "results.xml").is_file():
        raise RuntimeError((result.stderr or result.stdout).strip())
    tests = ET.parse(work / "results.xml").findall(".//testcase")
    failed = [t for t in tests if t.find("failure") is not None]
    require(not any(t.find("error") is not None or t.find("skipped") is not None
                    for t in tests), label + " had skipped tests or errors")
    actual = (len(tests) - len(failed), len(failed))
    print(f"{label:10}  {actual[0]:2} passed   {actual[1]:2} failed")
    require(actual == (case["passed"], case["failed"]), label + " changed results")
    require(result.returncode == int(bool(failed)), label + " returned an unexpected exit code")
    for failure in failed:
        message = failure.find("failure").get("message", "")
        require("'ship' == 'hold'" in message, "The failure reason changed")
        if case["patch"] is None:
            require(failure.get("name").startswith("test_failed_retry_blocks_deploy["),
                    "Unexpected baseline failure")
        else:
            require(failure.get("name") == "test_correction_on_same_attempt",
                    "The failure was in a different test")
    return (work / "gate.py").read_bytes(), (work / "test_gate.py").read_bytes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--details", action="store_true", help="Show all pytest output")
    args = parser.parse_args()
    data = json.loads((ROOT / "results.json").read_text(encoding="utf-8"))
    print("Deploy gate   " + data["base_commit"][:7])
    saved = {}
    for entry in data["scenarios"]:
        with tempfile.TemporaryDirectory(prefix="deploygate-") as folder:
            saved[entry["label"]] = run_check(entry, Path(folder), args.details)
    require(saved["A-v2"][0] == saved["A-v4"][0], "A changed")
    require(saved["B-v3"][0] == saved["B-v5"][0], "B changed")
    require(saved["Original"][1] == saved["A-v2"][1] == saved["B-v3"][1],
            "Original test inputs changed")
    require(saved["A-v4"][1] == saved["B-v5"][1], "Expanded tests differ")
    print("Reproduced. A ignores the correction and returns ship. The expected result is hold.")
    print("B applies the last report for the tied attempt and holds the deploy.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
