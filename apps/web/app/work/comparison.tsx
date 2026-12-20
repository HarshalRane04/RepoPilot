import { useState } from "react";
import { ChevronRight, GitCompareArrows } from "lucide-react";
import { useSWRConfig } from "swr";
import type { ComparisonResult, Review } from "../../lib/api";
import { post } from "../../lib/http";
import { useAction, useResource } from "../data";
import { commandResult, testCounts } from "../lib/checks";
import { duration, eventTone, formatDate, plain } from "../lib/workspace";
import { Badge, Button, ErrorBox, Loading, Notice, Spinner } from "../components/ui";
import { CheckOutput } from "../components/check-output";
import { DownloadFile } from "../components/download";

type Check = Review["checks"][number];
type ComparisonProps = {
  check: Check; runId: string; digest: string; output: string; enabled: boolean; tests?: string[];
};
type OriginalLog = {
  job_id: string; validation_id: string; command: string; status: string; snapshot_hash: string;
  compared_patch_hash?: string; scope_hash?: string; working_directory?: string; stdout: string; stderr: string; test_paths?: string[];
};

function complete(record?: ComparisonResult | null) {
  return record?.status === "passed" || record?.status === "failed";
}

export function Comparison(props: ComparisonProps) {
  const { check, output, enabled, tests } = props;
  const original = check.comparison;
  const regression = check.regression;
  if (!original && !regression && !enabled) return null;
  const withTests = tests?.length ? tests : regression?.test_paths;
  return <section className="comparison" aria-label="Original vs patch">
    <div className="spread">
      <h3><GitCompareArrows size={15} />Original vs patch</h3>
      <small>Same command · separate copies</small>
    </div>
    {(original || enabled) && <Baseline {...props} record={original} tests={undefined} />}
    {!!withTests?.length && (regression || enabled) && <Baseline {...props} record={regression} tests={withTests} />}
    {(original || regression) && <div className="comparison-row patch">
      <strong>Patch</strong>
      <Outcome status={check.status} ms={check.duration_ms} output={output} />
    </div>}
    {complete(regression) && <p>{regression?.status === "failed" && check.status === "passed" ?
      "With the changed tests, the original failed and the patch passed. Inspect the failure to confirm it matches the bug." :
      regression?.status === "passed" && check.status === "passed" ?
      "Both passed with the changed tests. Check whether the suite exercises the bug." :
      "The patch still fails. Compare the errors in both logs."}</p>}
    {!complete(regression) && original && complete(original) && <p>{commandResult(original.status, check.status)}
      {!!withTests?.length && " The patch also changes tests."}</p>}
  </section>;
}

function Baseline({ check, runId, digest, enabled, record, tests }: ComparisonProps & { record?: ComparisonResult | null }) {
  const { mutate } = useSWRConfig();
  const action = useAction();
  const [expanded, expand] = useState(false);
  const status = record?.status;
  const path = record?.artifact_id ? `/runs/${record.source_run_id || runId}/artifacts/${record.artifact_id}` : null;
  const done = complete(record);
  const running = status === "queued" || status === "running";
  const log = useResource<OriginalLog>(done || status === "blocked" ? path : null, { revalidateOnFocus: false });
  const origin = record?.source_run_id && !tests ?
    !!record.scope_hash && log.data?.scope_hash === record.scope_hash && log.data.working_directory === record.working_directory :
    log.data?.validation_id === check.id && log.data.compared_patch_hash === digest;
  const valid = origin && log.data && log.data.job_id === record?.job_id &&
    log.data.status === status && log.data.command === check.command &&
    log.data.snapshot_hash === record?.snapshot_hash &&
    JSON.stringify(log.data.test_paths ?? []) === JSON.stringify(tests ?? []) &&
    JSON.stringify(record?.test_paths ?? []) === JSON.stringify(tests ?? []);
  const source = valid && log.data ? [log.data.stdout, log.data.stderr].filter(Boolean).join("\n") : "";
  const label = tests ? "regression" : "original";
  function run() {
    void action.run(async () => {
      try {
        await post(`/runs/${runId}/checks/${check.id}/compare`, { patch_hash: digest, test_paths: tests });
      } finally {
        await mutate(`/runs/${runId}/review`);
      }
    });
  }
  return <div className="comparison-baseline">
    <div className="comparison-row">
      <div>
        <strong>{tests ? "Original + changed tests" : "Original"}</strong>
        {record?.source_run_id && <small>Before edits</small>}
        {!!tests?.length && <code>{tests.join(", ")}</code>}
      </div>
      {running && <span className="inline info ink" role="status"><Spinner />{plain(status)}</span>}
      {!running && !done && enabled && <Button loading={action.pending} onClick={run}>
        {record ? "Retry comparison" : tests ? "Run with changed tests" : "Run on original"}
      </Button>}
      {done && status && <Outcome status={status} ms={record?.duration_ms} output={source} date={record?.completed_at} />}
    </div>
    <ErrorBox error={action.error} />
    {!done && <p>{record?.reason || (running ? "Checking a clean copy…" : tests ?
      "Run the same check on the original code with only these test files replaced or added." :
      "Check the original snapshot to see if this command already failed.")}</p>}
    {done && !path && <p>The comparison log is no longer available.</p>}
    <ErrorBox error={log.error} retry={() => log.mutate()} />
    {log.isLoading && <Loading>Opening {label} log…</Loading>}
    {log.data && !valid && <Notice tone="warning">This log could not be matched to the comparison.</Notice>}
    {valid && <button className="text-link" aria-expanded={expanded} onClick={() => expand(!expanded)}>
      <ChevronRight className={expanded ? "turn" : ""} size={14} />{expanded ? "Hide" : "Inspect"} {label} output
    </button>}
    {expanded && valid && path && <div className="baseline-output">
      <CheckOutput output={source} failed={status === "failed"} command={check.command + " · " + label} digest={record?.snapshot_hash} />
      <DownloadFile label={`Download ${label} log`} path={path} filename={`${label}-${check.id.slice(0, 8)}.json`} />
    </div>}
  </div>;
}

function Outcome({ status, ms, output, date }: { status: string; ms?: number | null; output: string; date?: string | null }) {
  return <div className="inline" title={date ? formatDate(date) : undefined}>
    <small>{[testCounts(output), duration(ms)].filter(Boolean).join(" · ")}</small>
    <Badge dot tone={eventTone(status)}>{plain(status)}</Badge>
  </div>;
}
