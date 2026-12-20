# Follow a change from report to reviewed patch

Use your own local [installation](QUICKSTART.md). The sample contains a real bug and real tests. Its source is synthetic. No sign-in or provider token is needed on a fresh local installation.

## 1. Find the failing case

In **New task**, choose **Try a sample**. Inspect the proposed pagination rule. An exact multiple of the page size should not add another page. Choose **Create plan**. Open **Changes** and check that only `pagination.py` would change. The preview has not yet been executed.

## 2. Check the proposal

Choose **Approve & run**. Open **Agents**. If the job finishes before the view opens, choose the recent run. Look for the repository, revision, check, recorded file, stages and their durations. The built-in sample should have no model calls. Follow the link to the patch or open **Checks** from the task.

## 3. Verify what a passing check means

Expand the check and choose **Run on original**. Inspect the original failures alongside the passing patch. The sample should have three failures on the original and seven passes on the patch. Check the command and directory. A passing command on both versions would give weaker evidence for this fix.

## 4. Finish a local review

Read the diff and the scan result. Add a private note, mark the file **Viewed**, then **Finish local review**. Open **Prepare update** to see the difference between a validated patch and a completed local review. Copy only what you want to share. No service is notified.

## 5. Try your own work

- For a developer checkout, use the [Git helper](QUICKSTART.md#review-an-existing-git-change). Compare the proposed change with an existing staged edit. Include any new test by name. Inspect **Bring back to Git** after review.
- For a free-form bug, import a trusted package with its test config. Run the original first if a check is available. Use **Edit files** or [connect a coding tool](INTEGRATIONS.md#connect-a-coding-tool-to-a-task). Returning a proposal requires another review.
- For a read-only review, open **Reviews → Open GitHub PR** and paste a public PR link such as [Flask #6168](https://github.com/pallets/flask/pull/6168). Switch to **Tests first**, inspect missing diff warnings and open **Checks**. Return to the same file. Live check states and unauthenticated GitHub rate limits can change.

The [verification log](VERIFICATION.md) explains the synthetic fixtures and what remains unverified.
