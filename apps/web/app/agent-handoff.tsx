import { ArrowRight, ChevronRight, FileCode2, LockKeyhole, Search, Terminal } from "lucide-react";
import { useState } from "react";
import type { Task } from "../lib/api";
import { publicApiBaseUrl, request } from "../lib/http";
import { useAction, useDebounced, useQueue, useResource, useWorkspace } from "./data";
import { clients, launch, oneShotCommand, sessionPrompt, setup, type AgentClient, type AgentScope, type Share } from "./lib/handoff";
import { CodingSessions } from "./components/coding-sessions";
import { distinctRefs } from "./lib/agents";
import { repositoryFor, repositoryName, taskNumber } from "./lib/workspace";
import { Badge, Button, CopyButton, Dialog, ErrorBox, Loading, Notice, Pager, Status } from "./components/ui";

type Props = { task?: Task; initial?: AgentClient; close: () => void };

export default function AgentHandoff({ task, initial = "codex", close }: Props) {
  const [client, setClient] = useState<AgentClient>(initial);
  const [selected, setSelected] = useState(task);
  return <Dialog title="Connect a coding tool" close={close} className="handoff-dialog">
    <div className="filters" role="group" aria-label="Coding tool">
      {(Object.keys(clients) as AgentClient[]).map(key =>
        <button key={key} aria-pressed={client === key} onClick={() => setClient(key)}>{clients[key]}</button>)}
    </div>
    {selected ? <>
      <div className="selected-task">
        <div><span className="quiet">{taskNumber(selected.number)}</span> <strong>{selected.title}</strong></div>
        {!task && <Button variant="ghost" onClick={() => setSelected(undefined)}>Change</Button>}
      </div>
      <Connection key={selected.id} current={selected} client={client} close={close} />
    </> : <ChooseTask select={setSelected} />}
  </Dialog>;
}

function ChooseTask({ select }: { select: (task: Task) => void }) {
  const { data } = useWorkspace();
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const term = useDebounced(query.trim());
  const waiting = term !== query.trim();
  const list = useQueue("all", term, undefined, offset);
  const page = list.data;
  const references = distinctRefs(page?.items ?? []);
  function results() {
    if (waiting) return <Loading>Searching tasks…</Loading>;
    if (list.error) return <ErrorBox error={list.error} retry={list.mutate} />;
    if (!page) return <Loading />;
    return <>
      {page.items.length > 0 ? <div key={page.offset} className="choose-agent-task">
        {page.items.map(item => <button key={item.id} onClick={() => select(item)}>
          <span>{item.title}<small>
            <span>{repositoryName(repositoryFor(data.repositories, item.repository_id))}</span>
            <code title={references.get(item.id)?.title}>{taskNumber(item.number)} · {references.get(item.id)?.short}</code>
          </small></span>
          <Status status={item.status} /><ChevronRight size={15} />
        </button>)}
      </div> : <p>{query || offset ? "No matching tasks." : "Create a task before connecting a coding tool."}</p>}
      <Pager offset={page.offset} total={page.total} limit={page.limit} change={setOffset} />
    </>;
  }
  return <>
    <label className="input-icon"><Search size={15} />
      <input data-autofocus type="search" maxLength={120} placeholder="Search by title, repo, task ID or revision"
        aria-label="Choose a task for the agent" value={query} onChange={e => { setOffset(0); setQuery(e.target.value); }} />
    </label>
    {results()}
    <a href="#new-task" className="text-link">New task <ArrowRight size={14} /></a>
  </>;
}

function Connection({ current, client, close }: { current: Task; client: AgentClient; close: () => void }) {
  const { refresh } = useWorkspace();
  const path = "/integrations/tasks/" + encodeURIComponent(current.id);
  const { data: scope, error, mutate } = useResource<AgentScope>(path, { refreshInterval: 6000, revalidateOnMount: true });
  if (error) return <ErrorBox error={error} retry={mutate} />;
  if (!scope) return <Loading>Checking the current plan…</Loading>;
  if (scope.task !== current.id || scope.plan !== current.plan_id) {
    return <><CodingSessions view="dialog" task={current.id} plan={current.plan_id} />
    <Notice tone="info" action={<Button onClick={async () => {
      close();
      await refresh("/workspace/tasks/" + current.id);
      window.location.hash = "issues/" + current.id + "?tab=changes";
    }}>Review changes</Button>}>A new plan is available. Review its files before sharing or approving it.</Notice></>;
  }
  return <>
    <CodingSessions view="dialog" task={current.id} plan={current.plan_id} />
    <Permissions key={[client, scope.plan, scope.run, scope.can_repair].join(":")} scope={scope} client={client} />
  </>;
}

function Permissions({ scope, client }: { scope: AgentScope; client: AgentClient }) {
  const [model, setModel] = useState(client === "claude" ? "haiku" : "");
  const [share, setShare] = useState<Share>({ brief: false, files: false, propose: false });
  const [excerpt, setExcerpt] = useState<{ lines: string[]; digest: string; command: string; patch_hash?: string }>();
  const failedRun = scope.can_repair && scope.run ? scope.run : undefined;
  const preview = useAction();
  function showLines() {
    void preview.run(async () => {
      const result = await request<{ plan: string; task: string; lines: string[]; digest: string; command: string; run?: string; patch_hash?: string }>(
        `/integrations/tasks/${scope.task}/failure`, {
          method: "POST", intent: failedRun ? "preview-repair" : "preview-failure", body: { plan: scope.plan, run: failedRun },
        },
      );
      if (result.task !== scope.task || result.plan !== scope.plan || failedRun !== result.run) throw new Error("The plan changed. Reopen the handoff.");
      setExcerpt(result);
    });
  }
  const command = launch(client, scope, share, publicApiBaseUrl(), window.location.origin);
  const once = oneShotCommand(command, client, share, model.trim());
  const cli = client === "codex" || client === "claude";
  const editor = client === "vscode" ? "the servers section of VS Code’s MCP configuration" :
    client === "cursor" ? "the mcpServers section of Cursor’s MCP configuration" : "your client’s local stdio settings";
  function toggle(key: "brief" | "files" | "propose") {
    setShare(before => ({ ...before, [key]: !before[key],
      ...(key === "files" && before.repair && before.files && { propose: false }) }));
  }
  return <>
    <div className="share-scope">
      <h3><LockKeyhole size={15} /> One task <Badge tone={share.propose ? "warning" : "muted"}>
        {share.propose ? "May propose" : "Read only"}</Badge></h3>
      <p>Shares task status, repository, revision, planned and changed paths, commands and check results.
        Title, description and source are off by default.</p>
      <div className="handoff-base">
        <code>{scope.repository}</code>
        {scope.base && <code title={scope.base}>{scope.worktree_count || scope.git_copy_count ? "Snapshot " : ""}{scope.base.slice(0, 9)}</code>}
        {!!(scope.worktree_count || scope.git_copy_count) && scope.git_base && <code title={scope.git_base}>
          Git {scope.git_base.slice(0, 9)}{!!scope.worktree_count && ` + ${scope.worktree_count} local`}
          {!!scope.git_copy_count && ` · ${scope.git_copy_count} read-only helpers`}
        </code>}
        {scope.version && <span>Plan v{scope.version}</span>}
        <code title={scope.task}>Task {scope.task.slice(0, 8)}</code>
      </div>
      {scope.commands.length > 0 && <div className="handoff-checks">
        <span>Checks{scope.working_directory && scope.working_directory !== "." &&
          <> in <code>{scope.working_directory}</code></>}</span>
        {scope.commands.map((name, index) => <code key={index}>{name}</code>)}
      </div>}
      <label className="check"><input type="checkbox" checked={share.brief} onChange={() => toggle("brief")} />
        Include the task title and description</label>
      {(scope.original_check || failedRun) && <div className="share-failure">
        <div className="spread">
          <span>{failedRun ? "Failed patch · " + failedRun.slice(0, 8) : "Original check · " + scope.original_check?.status}</span>
          {(failedRun || scope.original_check?.status === "failed") && !excerpt &&
            <Button variant="ghost" loading={preview.pending} onClick={showLines}>Preview failure lines</Button>}
        </div>
        {failedRun && !excerpt && <p>To repair this attempt, preview and select its failure lines. Then allow access to the tested files.</p>}
        <ErrorBox error={preview.error} />
        {excerpt && <>
          {excerpt.patch_hash && <p><code>{excerpt.command}</code> · Patch {excerpt.patch_hash.slice(0, 9)}</p>}
          <pre>{excerpt.lines.join("\n")}</pre>
          <label className="check"><input type="checkbox" checked={!!share.failure}
            onChange={e => setShare({ ...share, failure: e.target.checked ? excerpt.digest : undefined,
              ...(failedRun && { repair: e.target.checked ? failedRun : undefined, files: false, propose: false }) })} />
            Allow reading these lines. Check for private data first.</label>
        </>}
      </div>}
      {scope.paths.length > 0 && <>
        {scope.snapshot && <label className="check"><input type="checkbox" checked={share.files} onChange={() => toggle("files")} />
          {share.repair ? "Allow reading planned files with the failed patch applied" : "Allow reading original files named in this plan"}</label>}
        <details className="allowed-files" open={share.files || share.propose}>
          <summary><ChevronRight size={14} /><FileCode2 size={14} /> {scope.paths.length} planned {scope.paths.length === 1 ? "path" : "paths"}</summary>
          {scope.paths.map(path => <code key={path}>{path}</code>)}
        </details>
      </>}
      {(scope.can_propose || (share.repair && share.files)) && <label className="check"><input type="checkbox" checked={share.propose} onChange={() => toggle("propose")} />
        {share.repair ? "Allow one repair proposal for plan v" : "Allow one replacement proposal for plan v"}{scope.version}</label>}
      {share.propose && <Notice tone="warning">{share.repair ?
        "The agent edits a copy of the failed patch. The complete change keeps the same checks and needs fresh approval. The failed run stays in history." :
        "Replaces this waiting plan with a new version that stays within the planned files and keeps the same checks. Review and approve it separately."}</Notice>}
    </div>
    {command ? <>
      <details className="setup-steps">
        <summary><ChevronRight size={14} />First time setup · Node.js 22.18+ and a local checkout</summary>
        <p>In a terminal at the RepoPilot root, run this once per shell. Keep the same terminal for the next step.</p>
        <Snippet value={setup} label="Copy setup" />
      </details>
      <details className="setup-steps">
        <summary><ChevronRight size={14} />Test connection {cli && "and sign-in"} · No model call</summary>
        <p>Checks the task and the selected permissions through MCP. {cli
          ? clients[client] + " uses its own login. Setting a model key in RepoPilot does not sign you in."
          : "Connect your editor separately after this check passes."}</p>
        <Snippet value={command + " --doctor"} label="Copy connection check" />
      </details>
      <div className="launch-steps">
        <h3><Terminal size={15} />{cli ? "Start " + clients[client] : "Generate client settings"}</h3>
        <p>{cli ? "Run in your working repository. This opens one CLI session. It doesn’t change your saved configuration."
          : "Run locally, inspect the output and merge the entry into " + editor + "."}</p>
        <Snippet value={command} label="Copy command" />
        <details className="setup-steps">
          <summary><ChevronRight size={14} />Suggested prompt for {clients[client]}</summary>
          <Snippet value={sessionPrompt(share)} label="Copy prompt" />
        </details>
        {cli && <details className="setup-steps run-once">
          <summary><ChevronRight size={14} />Run once with {clients[client]}</summary>
          <p>Runs in a temporary folder with the CLI’s terminal tools disabled.
            {share.propose ? " Allows one proposal. You still approve it and run checks in RepoPilot." :
              " Summarizes results and links back to the task."} Your CLI account may be billed.
            {client === "claude" && " Claude Code gets a $0.10 API budget."}</p>
          <p>Track this session in Agents. RepoPilot records the client, tool counts, timing and returned plan.
            Terminal output stays in your terminal.</p>
          {share.propose && (!share.brief || !share.files) ?
            <Notice>For a one-time proposal, select the task description and planned files first.</Notice> : <>
              <label className="field">Model ID
                <input value={model} maxLength={80} autoComplete="off" spellCheck={false}
                  placeholder={client === "codex" ? "Choose a model from Codex /model" : "haiku"}
                  onChange={e => setModel(e.target.value)} />
              </label>
              {once ? <Snippet value={once} label="Copy one-time command" /> :
                model && <span role="alert">Enter only the model ID from your CLI.</span>}
            </>}
        </details>}
        <p>Your client may send the data you share to its model.</p>
      </div>
    </> : <Notice tone="warning">Use the loopback API and web app on this computer, then reopen the task.</Notice>}
    <small className="quiet">These permissions cover the RepoPilot connector. Other tools and terminal access follow your client settings.</small>
  </>;
}

function Snippet({ value, label }: { value: string; label: string }) {
  return <div className="handoff-command">
    <code>{value}</code><CopyButton key={value} label={label} value={value} />
  </div>;
}
