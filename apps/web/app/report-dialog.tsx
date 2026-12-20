import { ArrowRight, ArrowUpRight, Check, Link2, LockKeyhole, Paperclip, ScanText } from "lucide-react";
import { useState } from "react";
import { post, request } from "../lib/http";
import { useAction, useResource, useWorkspace } from "./data";
import { Button, Dialog, ErrorBox, Notice } from "./components/ui";
import { ReportLink } from "./components/report-link";
import { examples, names, publicReader, type Provider, type Connections, type InspectedReport, type Report } from "./lib/reports";
import { formatDate, taskNumber } from "./lib/workspace";

type Props = {
  initial: string;
  current?: string;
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
  gitlab: {
    field: "GitLab access token",
    help: "Use a glpat- token with read_api access to this project.",
    url: "https://docs.gitlab.com/user/profile/personal_access_tokens/",
  },
  jira: {
    field: "Jira API token",
    help: "Create a scoped token with permission to read issues on this site.",
    url: "https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/",
  },
  sentry: {
    field: "Sentry auth token",
    help: "Use a token with event:read for this organization. Only the issue summary is imported.",
    url: "https://docs.sentry.io/api/guides/create-auth-token/",
  },
  slack: {
    field: "Slack bot token",
    help: "Use a bot in the channel. Public channels need channels:read and channels:history. Private channels need groups:read and groups:history.",
    url: "https://docs.slack.dev/apis/web-api/using-the-conversations-api/",
  },
};

export default function ReportDialog({ initial, current, hint, attach, close, remaining, preserveTitle }: Props) {
  const { data, notify, open } = useWorkspace();
  const [url, setUrl] = useState(initial);
  const [link, setLink] = useState<InspectedReport>();
  const [report, setReport] = useState<Report>();
  const [privateRead, setPrivateRead] = useState(false);
  const [email, setEmail] = useState("");
  const [secret, setSecret] = useState("");
  const [replace, setReplace] = useState(false);
  const [remember, setRemember] = useState(false);
  const [excerpt, setExcerpt] = useState("");
  const [keepTitle, setKeepTitle] = useState(false);
  const status = useResource<Connections>("/integrations");
  const action = useAction();
  const target = link?.provider ?? (hint && Object.hasOwn(names, hint) ? hint as Provider : null);
  const replacing = current && link && link.url !== current;
  const credential = link && link.provider !== "github" && (!publicReader(link.provider) || privateRead) ? link.provider : null;
  const needsSecret = credential && (replace || !link?.saved);
  const heading = target === "slack" ? "Attach a Slack message" : target ? "Attach a " + names[target] + " issue" : "Attach a source";
  const title = keepTitle ? report?.title || "" : "";
  const exceeded = excerpt.trim().length > remaining;
  const pull = link?.provider === "github" && action.error.includes("pull request") ?
    link.url.replace("/issues/", "/pull/") : null;

  function reset() {
    action.clear();
    setLink(undefined);
    setReport(undefined);
    setPrivateRead(false);
    setEmail("");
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
        body: {
          url: link.url, provider: link.provider, remember: persist,
          credential: needsSecret ? secret.trim() : undefined,
          email: needsSecret && credential === "jira" ? email.trim() : undefined,
          use_saved: !!credential && !needsSecret,
          use_installation: link.provider === "github" && privateRead,
        },
      });
      if (link.url !== result.url) throw new Error("The provider returned a different report.");
      setSecret("");
      setEmail("");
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
          placeholder={examples[target ?? "linear"]} />
      </label>
      <p>Check a link from Linear, Slack, GitHub, Jira Cloud, GitLab.com or Sentry. You choose whether to preview its text.</p>
      <div className="spread">
        <span className="small quiet">Checks this workspace only</span>
        <Button type="submit" variant="primary" disabled={!url.trim()} loading={action.pending}>Check link <ArrowRight size={14} /></Button>
      </div>
    </form> : <>
      <div className="spread report-identity">
        <ReportLink url={link.url} />
        <Button variant="ghost" onClick={reset} disabled={action.pending}>Change link</Button>
      </div>
      {replacing && <Notice tone="warning">
        This will replace <ReportLink url={current} />. Your draft keeps its title and text. Any new excerpt goes at the end.
      </Notice>}
      {!!link.related.length && <div className="related-list">
        <h3>Already linked to</h3>
        {link.related.map(item => <a key={item.id} href={"#issues/" + item.id}>
          <code>{taskNumber(item.number)}</code><span>{item.title}</span><small>{item.name}</small><ArrowUpRight size={14} />
        </a>)}
      </div>}
      {!report && (link.can_read ? <form className="source-form" onSubmit={e => { e.preventDefault(); read(); }}>
        <p>{link.provider === "sentry" ? "Preview the issue summary without individual events." :
          link.provider === "slack" ? "Preview one channel message or reply. RepoPilot checks the channel type first and excludes direct messages, including group DMs." :
          "Preview the title and description, or keep a link to the original issue."}</p>
        {publicReader(link.provider) && (link.can_use_installation || (link.provider !== "github" && status.data?.local_owner)) &&
          <label className="check"><input type="checkbox" checked={privateRead} disabled={action.pending} onChange={e => {
            setPrivateRead(e.target.checked); setSecret(""); setEmail(""); setReplace(false); setRemember(false); action.clear();
          }} />{link.provider === "github" ? "Use the connected GitHub App" : "Use a credential for a private issue"}</label>}
        {credential && (needsSecret ? <>
          {credential === "jira" && <label className="field">Atlassian account email
            <input type="email" required autoComplete="off" value={email} maxLength={254}
              disabled={action.pending} onChange={e => { setEmail(e.target.value); action.clear(); }} />
          </label>}
          <label className="field">{access[credential].field}
            <input type="password" autoComplete="off" value={secret} maxLength={2048}
              disabled={action.pending} onChange={e => { setSecret(e.target.value); action.clear(); }} />
          </label>
          <p className="quiet">{access[credential].help}{" "}
            <a className="text-link" href={access[credential].url} target="_blank" rel="noreferrer">Setup guide <ArrowUpRight size={13} /></a>
          </p>
          <label className="check"><input type="checkbox" checked={remember} disabled={action.pending}
            onChange={e => setRemember(e.target.checked)} />{status.data?.[credential]
              ? "Replace the saved credential after a successful read"
              : "Save encrypted for this workspace after a successful read"}</label>
        </> : <div className="spread"><span className="inline small"><LockKeyhole size={14} />Use saved credential</span>
          <button className="text-link" type="button" disabled={action.pending} onClick={() => { setReplace(true); action.clear(); }}>Use another</button>
        </div>)}
        <div className="end">
          <Button icon={ScanText} type="submit" loading={action.pending}
            disabled={!!needsSecret && (!secret.trim() || (credential === "jira" && !email.trim()))}>Preview text</Button>
          <Button variant="primary" icon={Link2} disabled={action.pending} onClick={() => attach(link.url)}>{replacing ? "Replace link" : "Attach link"}</Button>
        </div>
      </form> : <>
        <p>{link.provider === "sentry" && status.data?.local_owner
          ? "Use a Sentry link with your organization name to preview text, or keep the link as is."
          : "Keep a reference with your task. Open the original to copy any details you want to include."}</p>
        <div className="end"><Button icon={Link2} variant="primary" onClick={() => attach(link.url)}>{replacing ? "Replace link" : "Attach link"}</Button></div>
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
          <Button icon={Paperclip} onClick={() => attach(link.url)}>{replacing ? "Replace link only" : "Link only"}</Button>
          <Button icon={Check} variant="primary" disabled={exceeded || (!title && !excerpt.trim())}
            onClick={() => attach(link.url, { title, text: excerpt })}>{replacing ? "Replace and append" : "Add to draft"}</Button>
        </div>
      </>}
    </>}
    <ErrorBox error={action.error} />
    {pull && <button className="text-link" onClick={() => { close(); open({ pull }); }}>
      Review pull request <ArrowRight size={14} /></button>}
  </Dialog>;
}
