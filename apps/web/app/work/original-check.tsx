import { ChevronRight, FilePenLine, Play, Terminal } from "lucide-react";
import type { ComparisonResult } from "../../lib/api";
import { post } from "../../lib/http";
import { CheckOutput } from "../components/check-output";
import { Badge, Button, ErrorBox, Loading, Notice, Spinner } from "../components/ui";
import { useAction, useResource, useWorkspace } from "../data";
import { ReuseRequest } from "./reuse-request";
import { setupAdvice, testCounts } from "../lib/checks";
import { checkReferences, type SourceRef } from "../lib/source";
import { duration, eventTone, plain } from "../lib/workspace";

type Check = { available: false; reason?: string } | {
  available: true; scope_hash: string; snapshot_hash: string; command: string; working_directory: string;
  result: ComparisonResult | null;
};
type Log = {
  job_id: string; snapshot_hash: string; command: string; status: string; working_directory: string;
  scope_hash: string; stdout: string; stderr: string;
};

const running = (state?: string) => state === "queued" || state === "running";

type OriginalProps = { id: string } & (
  | { recordedRun: string; edit?: never; blocker?: never; noTests?: never }
  | { recordedRun?: never; edit: (refs: SourceRef[]) => void; blocker: string; noTests?: boolean }
);

export function OriginalCheck({ id, edit, blocker, noTests, recordedRun }: OriginalProps) {
  const { data } = useWorkspace();
  const endpoint = "/local/original/" + id;
  const action = useAction();
  const request = useResource<Check>(recordedRun ? endpoint + "?recorded_run=" + encodeURIComponent(recordedRun) : endpoint, {
    refreshInterval: current => current?.available && running(current.result?.status) ? 1200 : 0,
  });
  const check = request.data?.available ? request.data : undefined;
  const result = check?.result;
  const done = result?.status === "passed" || result?.status === "failed";
  const path = (done || result?.status === "blocked") && result.source_run_id && result.artifact_id ?
    `/runs/${result.source_run_id}/artifacts/${result.artifact_id}` : null;
  const log = useResource<Log>(path, { revalidateOnFocus: false });
  const file = log.data;
  const valid = file && check && result && file.job_id === result.job_id && file.status === result.status &&
    file.scope_hash === check.scope_hash && file.snapshot_hash === check.snapshot_hash &&
    file.command === check.command && file.working_directory === check.working_directory;
  const output = valid ? [file.stdout, file.stderr].filter(Boolean).join("\n") : "";
  const advice = check && result?.status === "failed" ? setupAdvice(check.command, output) : "";
  const active = running(result?.status);
  function run() {
    if (!check || recordedRun) return;
    void action.run(async () => {
      const state = await post<Check>(endpoint, { scope_hash: check.scope_hash });
      await request.mutate(state, false);
    });
  }
  if (recordedRun && request.data && (!result || result.source_run_id !== recordedRun)) return null;
  const editButton = edit && <Button icon={FilePenLine} variant={done || !check ? "primary" : "default"}
    onClick={() => edit(checkReferences(output, check?.working_directory))}>Edit files</Button>;
  return <section className="source-check" aria-label="Original check">
    {check && <div className="original-run">
      <div className="spread">
        <div className="inline"><Terminal size={15} /><strong>{recordedRun ? "Original check · read only" : "Original snapshot"}</strong>
          <code title={check.snapshot_hash}>{check.snapshot_hash.slice(0, 8)}</code></div>
        {result && <div className="inline" role="status">
          <small>{[testCounts(output), duration(result.duration_ms)].filter(Boolean).join(" · ")}</small>
          {active && <Spinner />}<Badge tone={eventTone(result.status)}>{plain(result.status)}</Badge>
        </div>}
      </div>
      <div className="source-command">
        <code>{check.working_directory === "." ? "Repository root" : check.working_directory}</code>
        <ChevronRight size={14} /><code>{check.command}</code>
      </div>
      {!result && noTests && /^(?:python -m pytest|pytest)$/.test(check.command) && <Notice tone="warning"
        action={!recordedRun && <ReuseRequest label="Try another snapshot" />}>
        This snapshot has no detected test files. Check discovery before running pytest.
      </Notice>}
      {result?.status === "blocked" && <Notice tone="warning" action={!recordedRun && <ReuseRequest label="Try another snapshot" />}>
        {result.reason || "The original check could not complete. Check the selected files and configuration."}
      </Notice>}
      {!recordedRun && !done && result?.status !== "blocked" && <p className="small">{result?.reason || (active ? "Checking a separate copy of the original files…" :
        "Run this command in the sandbox before editing. The plan stays unapproved.")}</p>}
      <ErrorBox error={action.error} retry={() => request.mutate()} />
      {!recordedRun && !done && !active && <div className="actions">
        <Button icon={Play} variant="primary" loading={action.pending} disabled={!data.runtime.queue_enabled} onClick={run}>
          {result ? "Retry original check" : "Run original check"}
        </Button>
        {!data.runtime.queue_enabled && <small>Enable the worker queue first.</small>}
      </div>}
      {log.isLoading && <Loading>Opening original output…</Loading>}
      <ErrorBox error={log.error} retry={() => log.mutate()} />
      {((file && !valid) || (done && !path)) && <Notice tone="warning">The original log could not be verified.</Notice>}
      {advice && <Notice tone="warning" action={!recordedRun && <ReuseRequest label="Try another snapshot" />}>{advice}</Notice>}
      {valid && result?.status === "failed" && <CheckOutput output={output} failed command={check.command} digest={check.snapshot_hash} />}
      {valid && (result?.status === "passed" || result?.status === "blocked") && <details className="disclosure">
        <summary><ChevronRight size={14} />View original output</summary>
        <CheckOutput output={output} failed={false} command={check.command} />
      </details>}
    </div>}
    {request.isLoading && <Loading>Looking up the original check…</Loading>}
    <ErrorBox error={request.error} retry={() => request.mutate()} />
    {request.data && !request.data.available && request.data.reason && <p className="quiet">{request.data.reason}</p>}
    {edit && <div className="edit-prompt"><p>{blocker}</p>{editButton}</div>}
  </section>;
}
