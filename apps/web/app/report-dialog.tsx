import { ArrowRight, ArrowUpRight, Check, Link2, LockKeyhole, Paperclip, ScanText } from "lucide-react";
import { useState } from "react";
import { post, request } from "../lib/http";
import { useAction, useResource, useWorkspace } from "./data";
import { Button, Dialog, ErrorBox, Notice } from "./components/ui";
import { ReportLink } from "./components/report-link";
import { names, type Connections, type InspectedReport, type Report } from "./lib/reports";
import { formatDate, taskNumber } from "./lib/workspace";

type Props = {
  initial: string;
  hint?: string | null;
  remaining: number;
  preserveTitle: boolean;
  attach: (url: string, excerpt?: Pick<Report, "text" | "title">) => void;
  close: () => void;
};

const access = {
  linear: {
    field: "Linear personal API key",
    help: "Choose read access for the relevant team.",
    url: "https://linear.app/docs/api-and-webhooks",
  },
  slack: {
    field: "Slack bot token",
    help: "Use a bot in this channel with channels:history or groups:history. Replies depend on token permissions.",
    url: "https://docs.slack.dev/reference/methods/conversations.history/",
  },
};

export default function ReportDialog({ initial, hint, attach, close, remaining, preserveTitle }: Props) {
  const { data, notify, open } = useWorkspace();
  const [url, setUrl] = useState(initial);
  const [link, setLink] = useState<InspectedReport>();
  const [report, setReport] = useState<Report>();
  const [secret, setSecret] = useState("");
  const [replace, setReplace] = useState(false);
  const [remember, setRemember] = useState(false);
  const [excerpt, setExcerpt] = useState("");
  const [keepTitle, setKeepTitle] = useState(false);
  const status = useResource<Connections>("/integrations");
  const action = useAction();
  const credential = link?.provider === "linear" || link?.provider === "slack" ? link.provider : null;
  const needsSecret = credential && (replace || !status.data?.[credential]);
  const heading = hint === "slack" ? "Attach a Slack message" : hint === "linear" ? "Attach a Linear issue" :
    hint === "github" ? "Attach a GitHub issue" : "Attach a source";
  const title = keepTitle ? report?.title || "" : "";
  const exceeded = excerpt.trim().length > remaining;
  const pull = link?.provider === "github" && action.error.includes("pull request") ?
    link.url.replace("/issues/", "/pull/") : null;

  function reset() {
    action.clear();
    setLink(undefined);
    setReport(undefined);
    setSecret("");
    setReplace(false);
    setRemember(false);
    setExcerpt("");
    setKeepTitle(false);
  }
  function inspect() {
    void action.run(async () => {
      const result = await post<InspectedReport>("/integrations/link", { url: url.trim() });
      setLink(result);
      setUrl(result.url);
    });
  }
  function read() {
    if (!link) return;
    void action.run(async () => {
      const persist = !!needsSecret && remember;
      const result = await request<Report>("/integrations/read", {
        method: "POST", intent: persist ? "save-reader" : undefined,
        body: { url: link.url, provider: link.provider, credential: needsSecret ? secret.trim() : undefined, remember: persist },
      });
      if (link.url !== result.url) throw new Error("The provider returned a different report.");
      setSecret("");
      setReport(result);
      setKeepTitle(!preserveTitle && !!result.title);
      setExcerpt(result.text || result.title);
      if (persist) {
        void status.mutate();
        notify(names[link.provider] + " credential saved locally.");
      }
    });
  }

  return <Dialog className="source-dialog" title={heading} close={close}>
    {!link ? <form className="source-form" onSubmit={e => { e.preventDefault(); inspect(); }}>
      <label className="field">Source URL
        <input data-autofocus type="url" required autoComplete="off" spellCheck={false} maxLength={2048}
          value={url} onChange={e => { action.clear(); setUrl(e.target.value); }} disabled={action.pending}
          placeholder={hint === "slack" ? "https://team.slack.com/archives/…" : hint === "github"
            ? "https://github.com/owner/repo/issues/123" : "https://linear.app/team/issue/DEV-123"} />
      </label>
      <p>Link a Linear issue, Slack channel message or GitHub issue. Jira Cloud, GitLab.com and Sentry support links only.</p>
      <div className="spread">
        <span className="small quiet">Checks this workspace only</span>
        <Button type="submit" variant="primary" disabled={!url.trim()} loading={action.pending}>Check link <ArrowRight size={14} /></Button>
      </div>
    </form> : <>
      <div className="spread report-identity">
        <ReportLink url={link.url} />
        <Button variant="ghost" onClick={reset} disabled={action.pending}>Change link</Button>
      </div>
      {!!link.related.length && <div className="related-list">
        <h3>Already linked to</h3>
        {link.related.map(item => <a key={item.id} href={"#issues/" + item.id}>
          <code>{taskNumber(item.number)}</code><span>{item.title}</span><small>{item.name}</small><ArrowUpRight size={14} />
        </a>)}
      </div>}
      {!report && (link.can_read ? <form className="source-form" onSubmit={e => { e.preventDefault(); read(); }}>
        <p>{credential
          ? "You can attach the link as is, or ask " + names[credential] + " for the text of this one " + (credential === "slack" ? "message." : "issue.")
          : "Preview the public title and description without using a GitHub token, or attach the link as is."}</p>
        {credential && (needsSecret ? <>
          <label className="field">{access[credential].field}
            <input type="password" autoComplete="off" value={secret} maxLength={2048}
              disabled={action.pending} onChange={e => { setSecret(e.target.value); action.clear(); }} />
          </label>
          <p className="quiet">{access[credential].help}{" "}
            <a className="text-link" href={access[credential].url} target="_blank" rel="noreferrer">Setup guide <ArrowUpRight size={13} /></a>
          </p>
          <label className="check"><input type="checkbox" checked={remember} disabled={action.pending}
            onChange={e => setRemember(e.target.checked)} />Save encrypted on this installation after a successful read</label>
        </> : <div className="spread"><span className="inline small"><LockKeyhole size={14} />Use saved credential</span>
          <button className="text-link" type="button" disabled={action.pending} onClick={() => { setReplace(true); action.clear(); }}>Use another</button>
        </div>)}
        <div className="end">
          <Button icon={ScanText} type="submit" loading={action.pending}
            disabled={!!needsSecret && !secret.trim()}>Preview text</Button>
          <Button variant="primary" icon={Link2} disabled={action.pending} onClick={() => attach(link.url)}>Attach link</Button>
        </div>
      </form> : <>
        <p>Keep a reference with your task. Open the original to copy any details you want to include.</p>
        <div className="end"><Button icon={Link2} variant="primary" onClick={() => attach(link.url)}>Attach link</Button></div>
      </>)}
      {report && <>
        {(report.state || report.updated) && <div className="spread small quiet">
          <span>{report.state}</span>{report.updated && <span>Updated {formatDate(report.updated)}</span>}
        </div>}
        {report.title && (preserveTitle ? <h3>{report.title}</h3> : <label className="check use-title">
          <input type="checkbox" checked={keepTitle} onChange={e => setKeepTitle(e.target.checked)} />
          <span>Use title · {report.title}</span></label>)}
        <label className="field">Excerpt to add to the task
          <textarea rows={7} spellCheck={false} value={excerpt} onChange={e => setExcerpt(e.target.value)} />
        </label>
        <div className="spread small">
          <span>{report.truncated && "Long report shortened. Check the original."}</span>
          <code className={exceeded ? "danger ink" : "quiet"}>{excerpt.trim().length}/{remaining}</code>
        </div>
        <Notice>Review third-party text and remove sensitive details. The task is visible in this workspace.
          {data.runtime.provider !== "mock" && " Submission can send its text to " + data.runtime.provider + "."}</Notice>
        <div className="end">
          <Button icon={Paperclip} onClick={() => attach(link.url)}>Link only</Button>
          <Button icon={Check} variant="primary" disabled={exceeded || (!title && !excerpt.trim())}
            onClick={() => attach(link.url, { title, text: excerpt })}>Add to draft</Button>
        </div>
      </>}
    </>}
    <ErrorBox error={action.error} />
    {pull && <button className="text-link" onClick={() => { close(); open({ pull }); }}>
      Review pull request <ArrowRight size={14} /></button>}
  </Dialog>;
}
