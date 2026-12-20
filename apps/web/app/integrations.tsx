import { ArrowRight, ChevronRight, CodeXml, GitPullRequest, Terminal, Unplug } from "lucide-react";
import dynamic from "next/dynamic";
import { useState } from "react";
import { request } from "../lib/http";
import { useAction, useResource, useWorkspace } from "./data";
import { Badge, Button, Dialog, ErrorBox, Notice, Title } from "./components/ui";
import { SourceIcon } from "./components/report-link";
import { names, publicReader, type Connections, type Reader } from "./lib/reports";
import { can } from "./lib/workspace";

import type { AgentClient } from "./lib/handoff";

const AgentHandoff = dynamic(() => import("./agent-handoff"));
const readers = [
  { id: "linear", text: "Start a task with the issue title, description and a link to the original.", action: "Attach issue" },
  { id: "slack", text: "Select one message or thread reply from a channel your bot can read.", action: "Attach message" },
  { id: "github", text: "Read a public issue or use your GitHub App for a connected repository.", action: "Attach issue" },
  { id: "gitlab", text: "Preview a GitLab.com issue from a project or subgroup.", action: "Attach issue" },
  { id: "jira", text: "Bring the summary and description of a Jira Cloud issue into your draft.", action: "Attach issue" },
  { id: "sentry", text: "Start from the issue title, event count and last occurrence. Event payloads stay in Sentry.", action: "Attach issue" },
] as const;

export default function Integrations() {
  const { data, open, notify, offline } = useWorkspace();
  const access = useResource<Connections>("/integrations");
  const [client, setClient] = useState<AgentClient>();
  const [remove, setRemove] = useState<Reader>();
  const action = useAction();
  const write = can(data.user.role, "write");

  function disconnect() {
    if (!remove) return;
    void action.run(async () => {
      await request("/integrations/" + remove, { method: "DELETE", intent: "remove-reader" });
      await access.mutate();
      notify(names[remove] + " credential removed.");
      setRemove(undefined);
    });
  }

  return <div className="page connectors">
    <Title title="Integrations" description="Bring a report into a task or open a change from your existing tools." />
    <ErrorBox error={access.error} retry={access.mutate} />
    <section className="connector-group">
      <h2>Issues and messages</h2>
      <p>Paste one link. Review the text before adding it to your draft. RepoPilot never posts a reply.</p>
      {readers.map(({ id, text, action }) => {
        const current = id !== "github" && access.data?.[id];
        const linkOnly = !publicReader(id) && !access.data?.local_owner;
        return <div key={id} className="connector">
          <div className="connector-icon"><SourceIcon provider={id} size={22} /></div>
          <div>
            <h3>{names[id]}
              {current ? <Badge tone="positive" dot>Credential saved</Badge>
                : <Badge>{publicReader(id) ? "Public access" : !access.data ? "Link" : linkOnly ? "Links only" : "Key required for text"}</Badge>}
            </h3>
            <p>{linkOnly && access.data ? "Add a reference link and select the details to paste into the task." : text}</p>
          </div>
          <div className="actions">
            {current && <Button variant="ghost" icon={Unplug} onClick={() => setRemove(id)}
              aria-label={"Disconnect " + names[id]}>Disconnect</Button>}
            {write && <a className="btn" href={"#new-task?attach=" + id} aria-label={action + " from " + names[id]}>{action}<ChevronRight size={14} /></a>}
          </div>
        </div>;
      })}
      {access.data?.local_owner && <Notice>Public previews need no key. For private reports, enter a read credential after checking the link.
        You can use it once or save it encrypted for that workspace.</Notice>}
    </section>
    <section className="connector-group">
      <h2>Coding agents</h2>
      <p>Choose one task and decide what to share over the Model Context Protocol (MCP).</p>
      {access.data?.local_owner ? <>
        <div className="connector">
          <div className="connector-icon"><Terminal size={22} /></div>
          <div><h3>Codex and Claude Code <Badge>Local CLI</Badge></h3>
            <p>Start a session with access to check results. Optionally let it return a proposal for review.</p></div>
          <div className="actions">
            <Button onClick={() => setClient("codex")}>Codex <ChevronRight size={14} /></Button>
            <Button onClick={() => setClient("claude")}>Claude Code <ChevronRight size={14} /></Button>
          </div>
        </div>
        <div className="connector">
          <div className="connector-icon"><CodeXml size={22} /></div>
          <div><h3>Cursor, VS Code and other clients</h3>
            <p>Generate an editor configuration for one task using local stdio.</p></div>
          <Button onClick={() => setClient("cursor")}>Configure <ChevronRight size={14} /></Button>
        </div>
      </> : access.data ? <Notice>Agent connections require the local installation owner.</Notice> : null}
    </section>
    <section className="connector-group">
      <h2>Code review</h2>
      <div className="connector">
        <div className="connector-icon"><GitPullRequest size={22} /></div>
        <div><h3>GitHub pull requests <Badge>{data.runtime.github_writes ? "Writes enabled" : "Writes off"}</Badge></h3>
          <p>Review files, keep private notes and revisit new commits. Connect a GitHub App for authorized repositories.</p>
          {can(data.user.role, "admin") && <a className="text-link" href="#settings/github">GitHub settings <ArrowRight size={13} /></a>}
        </div>
        <Button disabled={offline} onClick={() => open({ pull: "" })}>Open PR <ChevronRight size={14} /></Button>
      </div>
    </section>
    {client && <AgentHandoff initial={client} close={() => setClient(undefined)} />}
    {remove && <Dialog title={"Disconnect " + names[remove] + "?"} close={() => setRemove(undefined)}>
      <p>Removes this installation’s saved credential and disables any environment fallback. Existing links and task text stay in the workspace. The credential remains valid at {names[remove]} until you revoke it there.</p>
      <ErrorBox error={action.error} />
      <div className="end">
        <Button disabled={action.pending} onClick={() => setRemove(undefined)}>Cancel</Button>
        <Button variant="danger" loading={action.pending} onClick={disconnect}>Disconnect</Button>
      </div>
    </Dialog>}
  </div>;
}
