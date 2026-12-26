# Follow a change from report to reviewed patch

Use your own local [installation](QUICKSTART.md). The sample contains a real bug and real tests. Its source is synthetic. No sign-in or provider token is needed on a fresh local installation.

## 1. Find the failing case

In **New task**, choose **Try a sample**. Inspect the proposed pagination rule. An exact multiple of the page size should not add another page. Choose **Create plan**. Open **Changes** and check that only `pagination.py` would change. The preview has not yet been executed.

![The proposed one-line change, write scope, test command and approval controls](assets/walkthrough/plan.png)

## 2. Check the proposal

Choose **Approve & run**. Open **Agents**. If the job finishes before the view opens, choose the recent run. Look for the repository, revision, check, recorded file, stages and their durations. The built-in sample should have no model calls. Follow the link to the patch or open **Checks** from the task.

## 3. Verify what a passing check means

Expand the check and choose **Run on original**. Inspect the original failures alongside the passing patch. The sample should have three failures on the original and seven passes on the patch. Check the command and directory. A passing command on both versions would give weaker evidence for this fix.

![The original fails three of seven tests and the patch passes all seven](assets/walkthrough/checks.png)

## 4. Finish a local review

Read the diff and the scan result. Add a private note, mark the file **Viewed file**, then **Finish local review**. Open **Prepare update** to see the difference between a validated patch and a completed local review. Copy only what you want to share. No service is notified.

![Reviewed pagination fix in a split diff, ready to download](assets/walkthrough/finished.png)

## 5. Try your own work

- For a developer checkout, use the [Git helper](QUICKSTART.md#review-an-existing-git-change). Compare the proposed change with an existing staged edit. Include any new test by name. Inspect **Bring back to Git** after review.
- For a free-form bug, import a trusted package with its test config. Run the original first if a check is available. Use **Edit files** or [connect a coding tool](INTEGRATIONS.md#connect-a-coding-tool-to-a-task). Returning a proposal requires another review.
- For a read-only review, open **Reviews → Open GitHub PR** and paste a public PR link such as [Flask #6168](https://github.com/pallets/flask/pull/6168). Switch to **Tests first**, inspect missing diff warnings and open **Checks**. Return to the same file. Live check states and unauthenticated GitHub rate limits can change.

The [verification log](VERIFICATION.md) explains the synthetic fixtures and what remains unverified.

## Compare two Codex attempts

[Watch the 2:16 demo](https://harshalrane.me/#repopilot) or [replay the five checks locally](examples/deploy-gate/). Both patches pass the first 30 tests. One more test reveals what each patch does when a CI provider corrects a result for the same attempt.

As the local workspace owner, open **Changes → Compare attempts** on a task with two recorded patches from the same snapshot. Choose an earlier version and follow each **Checks** link. On wide screens, use **Split** to see the code side by side.

## Reproduce the shipping fee example

The existing tests check a $49 order and a $51 order. Add the missing boundary case and see whether it actually catches the bug.

Start RepoPilot on its default ports. Run these commands from its root in a POSIX shell. They create a separate temporary Git repository with a local example identity. Nothing is pushed.

```sh
example="$(mktemp -d)/delivery"
git init -q -b main "$example"
cat > "$example/fees.py" <<'PY'
def shipping_fee(subtotal):
    """Standard shipping is free for orders of $50 or more."""
    return 0 if subtotal > 50 else 5
PY
cat > "$example/test_fees.py" <<'PY'
from fees import shipping_fee


def test_small_order():
    assert shipping_fee(49) == 5


def test_large_order():
    assert shipping_fee(51) == 0
PY
git -C "$example" add fees.py test_fees.py
git -C "$example" -c user.name=Demo -c user.email=demo@example.invalid \
  commit -qm "Add standard delivery fees"
```

Now change the comparison and add a test in the same checkout. Leave both edits uncommitted.

```sh
cat >> "$example/test_fees.py" <<'PY'


def test_threshold_order():
    assert shipping_fee(50) == 0
PY
python3 - "$example/fees.py" <<'PY'
from pathlib import Path
import sys

path = Path(sys.argv[1])
path.write_text(path.read_text().replace("subtotal > 50", "subtotal >= 50"))
PY
python3 scripts/repopilot.py "$example" --review --check pytest
```

Check that the preview names only `fees.py` and `test_fees.py`. Send the selection to the local API.

```sh
python3 scripts/repopilot.py "$example" --review --check pytest \
  --title 'Apply free shipping at exactly $50' --send
```

Follow the printed link, inspect the two changes and choose **Approve & run**. Open **Checks**, run **Run on original**, then **Run with changed tests**.

| Copy | Expected result | What it tells you |
| --- | --- | --- |
| Original | 2 passed | Existing coverage missed the exact threshold. |
| Original + changed tests | 1 failed, 2 passed | Open **Inspect regression output**. `test_threshold_order` should report a $5 fee instead of $0. |
| Patch | 3 passed | The correction fixes that case and preserves both neighboring examples. |

![RepoPilot runs pytest on the original code, the original with the new boundary test, and the corrected patch.](assets/readme/original-vs-patch.png)

The results cover only these three inputs. Review the code before using it. The helper never stages or commits your proposed edits.
