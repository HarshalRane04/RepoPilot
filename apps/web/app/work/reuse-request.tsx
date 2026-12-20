import { useState } from "react";
import { CopyPlus, RefreshCw } from "lucide-react";
import { Button, Dialog, ErrorBox, Notice } from "../components/ui";
import { useAction, useWorkspace } from "../data";
import { copyRequest, draftKey, hasDraft, loadDraft } from "../lib/drafts";
import { canPlan, go, repositoryFor, repositoryName } from "../lib/workspace";
import { useDesk } from "./desk";

export function ReuseRequest({ label = "Reuse request" }: { label?: string }) {
  const { issue, writable } = useDesk();
  const { data, refresh, notify } = useWorkspace();
  const [open, setOpen] = useState(false);
  const [target, setTarget] = useState("");
  const action = useAction();
  if (!writable || !issue.body_text) return null;
  const current = repositoryFor(data.repositories, issue.repository_id);
  const choices = data.repositories.filter(repo => repo.snapshot && repo.id !== current?.id && canPlan(repo));
  const selected = choices.find(repo => repo.id === target);
  const occupied = !!selected && hasDraft(loadDraft(draftKey(data.user.username, selected.id)));
  function close() {
    setOpen(false);
    setTarget("");
    action.clear();
  }
  function reuse() {
    if (!selected) return;
    const result = copyRequest(draftKey(data.user.username, selected.id), issue);
    if (!result.ok) return notify(result.reason, "warning");
    close();
    go("new-task?repo=" + encodeURIComponent(selected.id));
    notify("Request copied. Confirm the target and checks before creating the new task.");
  }
  return <>
    <Button icon={CopyPlus} onClick={() => {
      setOpen(true);
      void action.run(() => refresh());
    }}>{label}</Button>
    {open && <Dialog title="Try another snapshot" close={close}>
      <p>Copy the title, request and source link into a new draft. The current plan, approvals and test results stay here.</p>
      <div className="spread">
        <h3>Target snapshot</h3>
        <Button variant="ghost" icon={RefreshCw} loading={action.pending}
          onClick={() => void action.run(() => refresh())}>Refresh list</Button>
      </div>
      <select aria-label="Target snapshot" value={selected?.id || ""} onChange={event => setTarget(event.target.value)}>
        <option value="">Choose an indexed snapshot</option>
        {choices.map(repo => <option key={repo.id} value={repo.id}>
          {repositoryName(repo)} · {repo.last_indexed_sha?.slice(0, 9)} · {repo.indexed_file_count} files
        </option>)}
      </select>
      {selected && <div className="small quiet">
        {selected.base_sha && <span>Git {selected.base_sha.slice(0, 10)} · </span>}
        {selected.test_file_count} test files
        {!!selected.worktree_count && ` · ${selected.worktree_count} local ${selected.worktree_count === 1 ? "edit" : "edits"}`}
        {selected.git_links && ` · ${Object.keys(selected.git_links).length} read-only helpers`}
        {!!selected.omitted_config_count && ` · ${selected.omitted_config_count} config files excluded`}
      </div>}
      {occupied && <Notice tone="warning" action={<a className="btn" href={`#new-task?repo=${target}`}>Open draft</a>}>
        This snapshot already has a draft in this tab. Finish it or choose a different snapshot.
      </Notice>}
      <ErrorBox error={action.error} retry={() => void action.run(() => refresh())} />
      <p>Missing files? Import a fresh copy with the checkout command and refresh this list. Choose the snapshot by revision and file count.</p>
      <div className="actions end">
        <Button onClick={close}>Cancel</Button>
        <Button variant="primary" disabled={!selected || occupied || action.pending} onClick={reuse}>Copy to new draft</Button>
      </div>
    </Dialog>}
  </>;
}
