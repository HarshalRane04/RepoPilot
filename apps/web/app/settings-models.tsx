import { useState } from "react";
import { ArrowUpRight, LockKeyhole, RefreshCw, ShieldCheck } from "lucide-react";
import type {
  ModelCatalogResponse, ModelProviderConfigStatus, ModelProviderVerificationResponse,
} from "../lib/api";
import { request } from "../lib/http";
import { useAction, useResource, useWorkspace } from "./data";
import { duration, formatDate, plain } from "./lib/workspace";
import { formatUsdPerToken, providerHasConfiguredApiKey } from "./lib/operator-console-state";
import { Badge, Button, Dialog, ErrorBox, Loading, Notice } from "./components/ui";

type ModelOptions = ModelCatalogResponse & {
  config: Pick<ModelProviderConfigStatus, "provider" | "model" | "configured_api_key_providers" | "api_key_configured" | "reasoning_level" | "base_url" | "verified_at"> & { tested_at: string | null };
  saved_key: { provider: string; revision: string } | null;
  can_use_local: boolean;
  fallback_enabled: boolean;
  embedding_source_transfer_enabled: boolean;
};
const path = "/settings/models/options";
export default function Models() {
  const options = useResource<ModelOptions>(path);
  if (options.error) return <ErrorBox error={options.error} retry={() => options.mutate()} />;
  if (!options.data) return <Loading />;
  const { provider, model } = options.data.config;
  return <ProviderSettings key={[provider, model, options.data.saved_key?.provider || ""].join("/")} initial={options.data} />;
}

function ProviderSettings({ initial }: { initial: ModelOptions }) {
  const { notify, refresh } = useWorkspace();
  const [live, setLive] = useState<ModelCatalogResponse | null>(null);
  const config = initial.config;
  const current = config.provider !== "mock";
  const [providerId, chooseProvider] = useState(current ? config.provider : "");
  const [modelId, chooseModel] = useState(current ? config.model : "");
  const [reasoning, chooseReasoning] = useState(config.reasoning_level || "");
  const [url, setUrl] = useState(config.base_url || "");
  const [verified, setVerified] = useState<ModelProviderVerificationResponse>();
  const [confirmation, setConfirmation] = useState<"local" | "test" | null>(null);
  const [removing, setRemoving] = useState<ModelOptions["saved_key"]>(null);
  const catalog = useAction();
  const local = useAction();
  const save = useAction();
  const verification = useAction();
  const providers = live?.providers || initial.providers;
  const provider = providers.find(p => p.id === providerId);
  const model = provider?.models.find(m => m.id === modelId);
  const selectedProviderHasConfiguredKey = providerHasConfiguredApiKey(config?.configured_api_key_providers, providerId);
  const busy = save.pending || verification.pending || catalog.pending || local.pending;
  async function testModel() {
    setConfirmation(null);
    await verification.run(async () => {
      setVerified(undefined);
      try {
        setVerified(await request<ModelProviderVerificationResponse>("/settings/models/test", {
          method: "POST", intent: "test-model-completion", body: { provider: config.provider, model: config.model },
        }));
      } finally {
        await refresh(path, "/settings/readiness");
      }
    });
  }
  async function useLocal() {
    setConfirmation(null);
    await local.run(async () => {
      await request("/settings/models/local", { method: "POST", intent: "use-local-planner" });
      await refresh(path, "/settings/readiness");
      notify("Switched the workspace to local planning.");
    });
  }
  async function forgetKey() {
    if (!removing) return;
    setRemoving(null);
    await local.run(async () => {
      try {
        await request("/settings/models/forget", { method: "POST", intent: "forget-model-key", body: removing });
      } finally {
        await refresh(path, "/settings/readiness");
      }
      notify("Removed the saved key. This workspace now uses local planning.");
    });
  }
  const price = model?.pricing ? [formatUsdPerToken(model.pricing.prompt), formatUsdPerToken(model.pricing.completion)] : [];
  return <>
    <section>
      <div className="spread"><h2>Active model</h2>
        <Badge tone={current && config.tested_at ? "positive" : "muted"}>
          {current ? config.tested_at ? "JSON tested " + formatDate(config.tested_at) :
            config.verified_at ? "Model listed · Inference untested" : "Untested" : "Built-in"}
        </Badge>
      </div>
      {current ? <>
        <code>{config.provider}/{config.model}</code>
        <p>{initial.fallback_enabled ? "Automatic fallback is enabled for provider errors." :
          "If this provider fails, the task reports the error."}</p>
        <div className="actions">
          <Button icon={ShieldCheck} loading={verification.pending} disabled={busy || !config.api_key_configured}
            onClick={() => setConfirmation("test")}>Verify with live call</Button>
          {initial.can_use_local && <Button disabled={busy} loading={local.pending}
            onClick={() => setConfirmation("local")}>Use local planner</Button>}
        </div>
        {!config.api_key_configured && <Notice tone="warning">Save an API key for this provider to enable model calls.</Notice>}
        <ErrorBox error={verification.error} />
        {verified && <Notice tone={verified.ok ? "positive" : "warning"}>{verified.detail} · {duration(verified.latency_ms)}</Notice>}
      </> : <p>The local planner supports explicit replacements. You can also edit files or review an existing change without model calls.</p>}
      {initial.saved_key ? <div className="spread">
        <p>Saved key · {initial.saved_key.provider}{config.api_key_configured ? "" : " · Inactive"}</p>
        {initial.can_use_local && <Button disabled={busy} onClick={() => setRemoving(initial.saved_key)}>
          Remove saved key
        </Button>}
      </div> : !!config.configured_api_key_providers?.length && <p>The provider key is managed in your environment.</p>}
      <ErrorBox error={local.error} />
      {removing && <Dialog title={`Remove the ${removing.provider} key?`} close={() => setRemoving(null)}>
        <p>This deletes the encrypted key from this workspace and switches everyone to the local planner.
          Requests already sent may finish. To revoke the key, use your provider’s dashboard.</p>
        <div className="actions end">
          <Button onClick={() => setRemoving(null)}>Keep key</Button>
          <Button variant="danger" onClick={forgetKey}>Remove key and use local planner</Button>
        </div>
      </Dialog>}
      {confirmation && <Dialog title={confirmation === "test" ? "Send one test prompt?" : "Switch to the local planner?"}
        close={() => setConfirmation(null)}>
        {confirmation === "test" ?
          <p>Test <code>{config.provider}/{config.model}</code> with a fixed request for a small JSON object.
            Provider charges may apply. No repository data is sent. The request allows up to 1,024 output tokens and runs once.</p> :
          <p>This affects the whole workspace. Local planning supports exact edits and testing.
            Any existing key stays configured for reuse. Wait for active runs to finish before switching.</p>}
        <div className="actions end">
          <Button onClick={() => setConfirmation(null)}>Cancel</Button>
          <Button variant="primary" onClick={confirmation === "test" ? testModel : useLocal}>
            {confirmation === "test" ? "Send test prompt" : "Switch planner"}
          </Button>
        </div>
      </Dialog>}
    </section>
    <section>
      <h3>External data transfer</h3>
      <p>A live provider may receive prompts, repository excerpts and tool output. Confirm your data-sharing policy before using it.</p>
      <p>Embedding source-transfer consent · {initial.embedding_source_transfer_enabled ? "Enabled" : "Disabled"}. Configured on the server.</p>
    </section>
    <section>
      <div className="spread"><h2>Configure a provider</h2>
        <Button icon={RefreshCw} disabled={busy} loading={catalog.pending} onClick={() => catalog.run(async () => {
          setLive(await request<ModelCatalogResponse>("/settings/models/catalog", { timeout: 60000 }));
        })}>Refresh live catalog</Button>
      </div>
      <p>{live ? "The provider response may include fallback entries." : "Showing the bundled options."} Refreshing contacts supported providers for model lists without sending repository content.</p>
      <ErrorBox error={catalog.error} />
      <form autoComplete="off" className="form-grid" onSubmit={e => {
        e.preventDefault();
        const form = e.currentTarget;
        const key = String(new FormData(form).get("key") || "").trim();
        save.run(async () => {
          await request("/settings/models/config", {
            method: "POST", intent: "save-model-provider",
            body: { provider: providerId, model: modelId.trim(), model_api_key: key || undefined,
              model_base_url: url.trim() || undefined, model_reasoning_level: reasoning || undefined },
          });
          const field = form.elements.namedItem("key");
          if (field instanceof HTMLInputElement) field.value = "";
          setVerified(undefined);
          await refresh(path, "/settings/readiness");
          notify("Saved model settings to encrypted local storage.");
        });
      }}>
        <label className="field">Provider
          <select disabled={busy} required value={providerId} onChange={e => {
            const next = providers.find(p => p.id === e.target.value);
            chooseProvider(e.target.value);
            chooseModel(next?.models[0]?.id || "");
            chooseReasoning("");
            setUrl(next?.id === config.provider ? config.base_url || "" : "");
            setVerified(undefined);
            save.clear();
          }}>
            <option value="">Select a provider</option>
            {providers.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}
          </select>
        </label>
        {provider && <>
          <label className="field">Model ID
            <input list="provider-models" required disabled={busy} placeholder="Select or enter a model" value={modelId}
              onChange={e => { chooseModel(e.target.value); chooseReasoning(""); setVerified(undefined); }} />
            <datalist id="provider-models">{provider.models.map(m => <option key={m.id} value={m.id}>{m.name}</option>)}</datalist>
          </label>
          <label className="field">API key
            <input key={providerId} name="key" type="password" autoComplete="new-password" spellCheck={false}
              placeholder={selectedProviderHasConfiguredKey ? "Already configured · leave blank to keep" : provider.api_key_env}
              required={!selectedProviderHasConfiguredKey} disabled={busy} />
          </label>
          <label className="field">Provider URL
            <input type="url" value={url} disabled={busy} placeholder={provider.default_base_url} onChange={e => setUrl(e.target.value)} />
          </label>
          {!!model?.reasoning_levels?.length && <label className="field">Reasoning
            <select disabled={busy} value={reasoning} onChange={e => chooseReasoning(e.target.value)}>
              <option value="">Provider default</option>{model.reasoning_levels.map(r => <option key={r} value={r}>{plain(r)}</option>)}
            </select>
          </label>}
          {model && <div className="full">
            <p>{model.context_window} context · {model.capabilities.join(" · ")}</p>
            {price.some(Boolean) && <p>Per token · input {price[0] || "unknown"} · output {price[1] || "unknown"}</p>}
          </div>}
          {provider.docs_url?.startsWith("https://") && <a className="text-link" href={provider.docs_url} target="_blank" rel="noreferrer">
            Provider docs <ArrowUpRight size={14} /></a>}
          <div className="full">
            {initial.saved_key && initial.saved_key.provider !== providerId && <Notice tone="warning">
              Saving a new key replaces your {initial.saved_key.provider} key in this workspace.
            </Notice>}
            <p>Saving checks the selected provider’s catalog and stores write-only credentials in encrypted local storage.</p>
            <ErrorBox error={save.error} />
          </div>
          <div className="actions full">
            <Button variant="primary" type="submit" icon={LockKeyhole} disabled={busy || !modelId.trim()} loading={save.pending}>Save provider</Button>
          </div>
        </>}
      </form>
    </section>
  </>;
}
