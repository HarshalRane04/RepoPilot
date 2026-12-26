# Which Codex patch would you ship?

[Watch the RepoPilot demo (2:16)](https://harshalrane.me/#repopilot) · [Read the original code](original/gate.py) · [Inspect the tests](original/checks.py)

A failed retry should block a release. In this example, a late success from an older attempt can turn the decision back to `ship`. Two Codex fixes pass all 30 tests. What happens if the CI provider corrects a result **for the same attempt**?

## Replay the five runs

From the RepoPilot repository root, use Git and Python 3.10 or newer with pytest installed.

```sh
python3 Docs/examples/deploy-gate/replay.py
```

<details>
<summary>Set up pytest in an isolated environment on macOS or Linux</summary>

```sh
python3 -m venv .venv
.venv/bin/python -m pip install pytest
.venv/bin/python Docs/examples/deploy-gate/replay.py --details
```

</details>

The [replay script](replay.py) applies each recorded patch to a fresh temporary copy. It checks the file hashes against [the recording](results.json), runs pytest and verifies which assertions failed. Use `--details` to see the individual failures. The replay succeeds when all five outcomes match, including the expected failures. It needs no Docker, API key or agent session. The gate only returns a decision and never deploys anything.

| Version | What changed | Passed | Failed |
| --- | --- | ---: | ---: |
| [Original](original/gate.py) | Last event for each job wins | 14 | 16 |
| [A · v2](A-v2.patch) | Keep the highest attempt in one pass | 30 | 0 |
| [B · v3](B-v3.patch) | Sort by attempt and keep the last result per job | 30 | 0 |
| [A · v4](A-v4.patch) | Add the correction test to A | 30 | 1 |
| [B · v5](B-v5.patch) | Add the identical test to B | 31 | 0 |

![Recorded comparison of v4 and v5. The single pass keeps the first report and fails one test. The stable sort keeps the last report and passes all 31.](../../assets/readme/codex-results.jpg)

## What the first 30 tests missed

The gate waits for both required jobs on the current commit. Only the highest attempt for each job counts. Six tests cover everyday cases. Another 24 exercise every delivery order of four events, including a failed retry and a passing result from an older commit.

Test 31 gives attempt two a passing result followed by a correction. In this example the later report is authoritative.

```python
def test_correction_on_same_attempt():
    green = Result(HEAD, "tests", 2, True)
    red = Result(HEAD, "tests", 2, False)
    assert decide(HEAD, [BUILD, green, red]) == "hold"
```

- **A returns `ship`.** Its strict `>` comparison keeps the first report on a tie.
- **B returns `hold`.** Python's stable sort preserves arrival order for equal attempts. The later report overwrites the earlier one.

A single pass can work too. Change `>` to `>=` in a copy of A and the later report wins. If a real provider can also deliver corrections out of order, the gate needs a trusted revision or sequence number.

## Try the last two runs in RepoPilot

Start [RepoPilot locally](../../../README.md#run-locally). From its repository root on macOS or Linux, create a disposable Git checkout with patch A and test 31. The last command previews the import.

```sh
demo="$PWD/Docs/examples/deploy-gate"
trial="$(mktemp -d)/deploy-gate"
git init -q "$trial"
cp "$demo/original/gate.py" "$trial/"
cp "$demo/original/checks.py" "$trial/test_gate.py"
git -C "$trial" add gate.py test_gate.py
git -C "$trial" -c user.name=Demo -c user.email=demo@example.invalid -c commit.gpgsign=false commit -qm 'Add release gate'
git -C "$trial" apply "$demo/A-v4.patch"
python3 scripts/repopilot.py "$trial" --review --check 'python -m pytest'
```

Confirm the preview only lists `gate.py` and `test_gate.py`. Send them to your local workspace.

```sh
python3 scripts/repopilot.py "$trial" --review --check 'python -m pytest' --send
```

1. Open the printed link and choose **Approve & run**. In **Checks**, look for `test_correction_on_same_attempt` and choose **Fix this patch**.
2. In `gate.py`, replace the entire loop between `latest = {}` and `if any(...)` with B's loop below. Leave the tests unchanged.
3. Review and approve the new version. Expect 31 passes. In **Changes → Compare attempts**, choose the previous run. On wide screens, **Split** shows the two loops side by side. Each **Checks** link opens that version's output.

```python
    for event in sorted((event for event in events if event.sha == head), key=lambda event: event.attempt):
        latest[event.job] = event
```

## How the comparison was recorded

Two Codex CLI sessions started from the same local example commit, `3e96e57`, with different instructions. For A, [RepoPilot's MCP connector](../../INTEGRATIONS.md#connect-a-coding-tool-to-a-task) shared the task and selected files. Codex was asked to filter by commit first and also changed retry handling. For B, Codex worked in a clean checkout with instructions to use a stable sort. We brought B into the same task through **Edit patch**.

Each run required approval. The video puts both recorded test summaries side by side. **Download patch** saved [B · v5](B-v5.patch), including the regression test.
