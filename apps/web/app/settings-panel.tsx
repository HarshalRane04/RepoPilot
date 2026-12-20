import { GitHubPicker } from "./components/github-picker";
import { useState } from "react";
import { ArrowUpRight, ChevronRight, Github, KeyRound, Laptop, LockKeyhole, Moon, ShieldCheck, Sun } from "lucide-react";
import type {
  GitHubAppVerificationResponse, GitHubOAuthConfigStatus, InstallationResponse, PolicyResponse, ReadinessResponse,
} from "../lib/api";
import { post, publicApiBaseUrl, request } from "../lib/http";
import { useAction, useResource, useWorkspace } from "./data";
import { can, formatDate, plain } from "./lib/workspace";
import { formatUsd, SETTINGS_TABS, settingsSlug } from "./lib/operator-console-state";
import { Badge, Button, CopyButton, ErrorBox, Loading, Notice, Title } from "./components/ui";
import { SignIn } from "./operator-console";
import Models from "./settings-models";

export default function Settings() {
  const { route, data } = useWorkspace();
  const tab = route.settingsTab || "GitHub";
  const admin = can(data.user.role, "admin");
  return <div className="page settings">
    <Title title="Settings" />
    <div className="filters" role="navigation" aria-label="Settings sections">
      {SETTINGS_TABS.map(name => <a key={name} href={"#settings/" + settingsSlug(name)}
        aria-current={name === tab ? "page" : undefined}>{name}</a>)}
    </div>
    <div className="setting-body" key={tab}>
      {route.params.get("github_error") && <Notice tone="danger">GitHub could not complete sign-in. Check the callback and credentials.</Notice>}
      {tab === "GitHub" ? <GitHub admin={admin} /> :
        tab === "Models" ? admin ? <Models /> : <Notice>Admin access is required for model settings.</Notice> :
        tab === "Display" ? <Appearance /> :
        tab === "Tool Permissions" ? <Tools /> : <Policy cost={tab === "Cost Limits"} />}
    </div>
  </div>;
}

function Appearance() {
  const { theme, setTheme } = useWorkspace();
  return <section>
    <h2>Appearance</h2>
    <p>Use the same theme for source, patch reviews and the workspace. Saved in this browser.</p>
    <div className="segments theme-select" role="group" aria-label="Color theme">
      {(["dark", "light", "system"] as const).map(value => {
        const Icon = value === "dark" ? Moon : value === "light" ? Sun : Laptop;
        return <button key={value} aria-pressed={value === theme} onClick={() => setTheme(value)}>
          <Icon size={16} />{plain(value)}
        </button>;
      })}
    </div>
  </section>;
}

function GitHub({ admin }: { admin: boolean }) {
  const { data } = useWorkspace();
  const { data: readiness, error, mutate } = useResource<ReadinessResponse>("/settings/readiness");
  const installs = useResource<InstallationResponse[]>("/installations");
  const github = installs.data?.filter(i => i.source_mode !== "local") || [];
  return <>
    <section className="integration-summary">
      <div className="spread"><h2><Github size={19} />GitHub</h2>
        <Badge tone={data.runtime.github_writes ? "warning" : "muted"}>{data.runtime.github_writes ? "Writes enabled" : "Writes disabled"}</Badge>
      </div>
      <p>Connect repositories directly from your verified GitHub App. Signing in with OAuth also lists repositories, with read-only discovery.</p>
      <div className="actions">
        {data.user.role === "owner" && <GitHubPicker label="Choose repositories" />}
        {data.user.mode === "github-oauth" ? <Badge tone="positive">Signed in as {data.user.username}</Badge> : <SignIn />}
        <a href="#repositories" className="text-link">Repositories <ArrowUpRight size={14} /></a>
      </div>
      <ErrorBox error={installs.error} retry={() => installs.mutate()} />
      {!!github.length && <dl className="details-list">{github.map(installation => <div key={installation.id}>
        <dt>{installation.account_name} · {installation.source_mode === "oauth_discovery" ? "OAuth" : "App"}</dt>
        <dd>{installation.repository_count} repositories</dd>
      </div>)}</dl>}
    </section>
    {admin ? <><Credentials kind="oauth" /><Credentials kind="app" /></> :
      <Notice>Workspace admins manage GitHub credentials.</Notice>}
    <ErrorBox error={error} retry={() => mutate()} />
    {readiness && <section>
      <h2>Integration checks</h2>
      <p>{plain(readiness.environment)} · {readiness.release_profile}</p>
      {readiness.integrations.map(integration => <details className="disclosure" key={integration.name}>
        <summary><ChevronRight size={14} />{integration.name}
          <Badge tone={integration.state === "verified" ? "positive" : integration.state === "missing" ? "warning" : "muted"}>
            {plain(integration.state)}</Badge>
        </summary>
        <div><p>{integration.detail}</p><p>{integration.next_step}</p></div>
      </details>)}
      {!!readiness.blockers.length && <details className="disclosure">
        <summary><ChevronRight size={14} />Release blockers ({readiness.blockers.length})</summary>
        <ul className="bullets">{readiness.blockers.map(message => <li key={message}>{message}</li>)}</ul>
      </details>}
      {!!readiness.warnings.length && <details className="disclosure">
        <summary><ChevronRight size={14} />Warnings ({readiness.warnings.length})</summary>
        <ul className="bullets">{readiness.warnings.map(message => <li key={message}>{message}</li>)}</ul>
      </details>}
    </section>}
  </>;
}

const oauthFields = [
  ["github_client_id", "Client ID"], ["github_client_secret", "Client secret"],
  ["github_owner_login", "Owner login", "REPOPILOT_GITHUB_OWNER_LOGIN"], ["github_oauth_callback_url", "Callback URL"],
  ["web_app_url", "Web app URL"], ["session_secret_key", "Session signing key"],
  ["github_api_base_url", "API base URL"], ["github_web_base_url", "GitHub web URL"],
];
const appFields = [
  ["github_app_id", "App ID"], ["github_app_slug", "App slug"], ["github_installation_id", "Installation ID"],
  ["github_webhook_secret", "Webhook secret"], ["github_private_key", "Private key (PEM)", "GITHUB_APP_PRIVATE_KEY"],
  ["github_private_key_path", "Private key path on the API server"],
];

function Credentials({ kind }: { kind: "oauth" | "app" }) {
  const { notify, refresh } = useWorkspace();
  const path = "/settings/github/" + kind;
  const config = useResource<GitHubOAuthConfigStatus>(path);
  const saving = useAction();
  const verifying = useAction();
  const [verify, setVerify] = useState<GitHubAppVerificationResponse>();
  const [editing, edit] = useState(false);
  const oauth = kind === "oauth";
  const fields = oauth ? oauthFields : appFields;
  const summary = config.data;
  const url = publicApiBaseUrl() + (oauth ? "/auth/github/callback" : "/webhooks/github");
  return <section>
    <div className="spread"><h2>{oauth ? "OAuth sign-in" : "GitHub App"}</h2>
      <Button icon={KeyRound} disabled={!summary || saving.pending} onClick={() => { saving.clear(); edit(!editing); }}>
        {editing ? "Cancel" : "Configure"}</Button>
    </div>
    <p>{oauth ? "Register this callback URL in the OAuth app." : "Use this webhook endpoint and subscribe to the repository events you want to track."}</p>
    <div className="copy-row"><code>{url}</code><CopyButton value={url} compact label={oauth ? "Copy callback URL" : "Copy webhook URL"} /></div>
    <ErrorBox error={config.error} retry={() => config.mutate()} />
    {summary && !editing && <dl className="details-list">
      {summary.fields.filter(f => !f.name.includes("VERIFIED")).map(f => <div key={f.name}>
        <dt>{fields.find(([key, , env]) => f.name === (env || key.toUpperCase()))?.[1] || f.name}</dt>
        <dd>{f.configured ? <Badge tone="positive">{plain(f.source)}</Badge> : "Not set"}</dd>
      </div>)}
    </dl>}
    {summary && editing && <form className="form-grid" autoComplete="off" onSubmit={e => {
      e.preventDefault();
      const form = e.currentTarget;
      const body = Object.fromEntries([...new FormData(form)].filter(([, value]) => String(value).trim()));
      if (!Object.keys(body).length) { notify("Enter a value to save.", "warning"); return; }
      saving.run(async () => {
        const result = await request<GitHubOAuthConfigStatus>(path, {
          method: "POST", body, intent: oauth ? "save-oauth-secrets" : "save-github-app-secrets",
        });
        form.reset();
        edit(false);
        setVerify(undefined);
        await config.mutate(result, false);
        await refresh("/settings/readiness");
        notify("Saved to encrypted local storage.");
      });
    }}>
      <p className="full">Blank fields keep existing values. Secrets are write-only and stored encrypted on this installation.
        {!oauth && " Saving App credentials clears prior verification."}</p>
      {fields.map(([name, label, env]) => {
        const field = summary.fields.find(f => f.name === (env || name.toUpperCase()));
        const placeholder = field?.configured ? "Already configured" : name === "github_oauth_callback_url" ? url : "";
        return <label key={name} className={"field" + (name === "github_private_key" ? " full" : "")}>
          {label}{name === "github_app_id" && " (required)"}
          {name === "github_private_key" ?
            <textarea rows={5} name={name} spellCheck={false} placeholder={placeholder} autoComplete="off" /> :
            <input type={field?.secret ? "password" : name.endsWith("_url") ? "url" : "text"} name={name} required={name === "github_app_id"}
              placeholder={placeholder} spellCheck={false} autoComplete={field?.secret ? "new-password" : "off"} />}
        </label>;
      })}
      <div className="full"><ErrorBox error={saving.error} /></div>
      <div className="actions full">
        <Button loading={saving.pending} variant="primary" type="submit" icon={LockKeyhole}>Save settings</Button>
        <span className="quiet small">{summary.encrypted ? "Encrypted storage" : "Storage unavailable"}</span>
      </div>
    </form>}
    {!oauth && !editing && <>
      <p>Verification requests a live installation token from GitHub.</p>
      <Button icon={ShieldCheck} loading={verifying.pending} onClick={() => verifying.run(async () => {
        const result = await post<GitHubAppVerificationResponse>(path + "/verify");
        setVerify(result);
        await refresh(path, "/settings/readiness");
      })}>Verify installation</Button>
      <ErrorBox error={verifying.error} />
      {verify && <Notice tone={verify.ok ? "positive" : "warning"}>{verify.detail} · {formatDate(verify.checked_at)}</Notice>}
    </>}
  </section>;
}

type Tool = { name: string; description: string; permission: string; required_states: string[]; requires_approved_plan: boolean;
  requires_github_write_mode: boolean; enabled: boolean; disabled_reason?: string };
function Tools() {
  const tools = useResource<{ tools: Tool[] }>("/tools");
  const [query, search] = useState("");
  if (tools.error) return <ErrorBox error={tools.error} retry={() => tools.mutate()} />;
  if (!tools.data) return <Loading />;
  const matches = tools.data.tools.filter(t => (t.name + t.description).toLowerCase().includes(query.toLowerCase()));
  return <section>
    <h2>Tool permissions</h2><p>Effective server rules. Each run also enforces the approved scope and current state.</p>
    <input type="search" aria-label="Filter tools" value={query} onChange={e => search(e.target.value)} placeholder="Filter tools…" />
    {matches.map(tool => <details className="disclosure" key={tool.name}>
      <summary><ChevronRight size={14} /><code>{tool.name}</code><Badge tone={tool.enabled ? "positive" : "muted"}>{plain(tool.permission)}</Badge></summary>
      <div><p>{tool.description}</p><p>{tool.disabled_reason}</p>
        <p>{tool.requires_approved_plan ? "Plan approval required" : "No plan gate"}{tool.requires_github_write_mode && " · GitHub writes required"}</p>
        <p>Allowed states · {tool.required_states.map(plain).join(", ") || "No state restriction"}</p>
      </div>
    </details>)}
    {!matches.length && <p>No matching tools.</p>}
  </section>;
}

function Policy({ cost }: { cost: boolean }) {
  const policy = useResource<PolicyResponse>("/settings/policy");
  const p = policy.data;
  if (policy.error) return <ErrorBox error={policy.error} retry={() => policy.mutate()} />;
  if (!p) return <Loading />;
  if (cost) return <section><h2>Model usage per run</h2>
    <dl className="details-list">
      <div><dt>Model calls</dt><dd>{p.max_llm_calls_per_run.toLocaleString()}</dd></div>
      <div><dt>Tokens</dt><dd>{p.max_tokens_per_run.toLocaleString()}</dd></div>
      <div><dt>Reported cost</dt><dd>{formatUsd(p.max_cost_per_run)} USD</dd></div>
    </dl>
    <p>RepoPilot checks the recorded usage before a request. A single request can cross a limit. When the provider omits prices,
      only the call and token counts apply. External tools such as Codex and Claude Code have separate billing.</p>
    <p>Open Activity on a task to see its usage.</p></section>;
  return <>
    <section><h2>Approval policy</h2><p>The current server policy evaluates file and command limits. An execution plan still needs explicit approval.</p>
      <dl className="details-list">
        <div><dt>Files before escalation</dt><dd>{p.max_files_changed_without_approval}</dd></div>
        <div><dt>Commands before escalation</dt><dd>{p.max_commands_without_approval}</dd></div>
      </dl>
    </section>
    {([["Allowed commands", p.allowed_commands], ["High-risk paths", p.high_risk_patterns], ["Blocked command fragments", p.blocked_command_fragments]] as const)
      .map(([title, items]) => <section key={title}><h3>{title}</h3><div className="tokens">{items.map(item => <code key={item}>{item}</code>)}</div></section>)}
  </>;
}
