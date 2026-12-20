import { Files, FolderOpen, GitCompareArrows, Upload, X } from "lucide-react";
import { useMemo, useRef, useState, type ChangeEvent } from "react";
import type { Project, SnapshotResult } from "../lib/api";
import { post } from "../lib/http";
import { useAction, useWorkspace } from "./data";
import { can, go } from "./lib/workspace";
import { PackageScripts, ReviewChecks } from "./components/review-checks";
import { byteSize, checkWarnings, packagePreview, proposedCheck, readSelection } from "./lib/import";
import { SourcePicker } from "./source-picker";
import { inventory, omittedConfig, type Inventory } from "./lib/source-inventory";
import { Badge, Button, CopyButton, Dialog, ErrorBox, IconButton, Notice } from "./components/ui";

export default function ImportDialog() {
  const { data, open, notify, refresh, setScope } = useWorkspace();
  const [project, setProject] = useState<Project | null>(null);
  const [original, setOriginal] = useState<Project | null>(null);
  const [picker, setPicker] = useState<Inventory | null>(null);
  const [source, setSource] = useState<"worktree" | "staged" | "branch" | "task">("worktree");
  const flag = { task: "--worktree", worktree: "--review", staged: "--staged", branch: "--base main" }[source];
  const cli = `python3 scripts/repopilot.py /path/to/project ${flag} --output review.json`;
  const [trusted, trust] = useState(false);
  const [skipped, setSkipped] = useState(0);
  const [id, setId] = useState(() => crypto.randomUUID());
  const files = useRef<HTMLInputElement>(null);
  const folder = useRef<HTMLInputElement>(null);
  const manifest = useRef<HTMLInputElement>(null);
  const action = useAction();
  const close = () => { if (!action.pending) open(null); };
  function change(next: Project | null) {
    setId(crypto.randomUUID());
    setProject(next);
    trust(false);
    action.clear();
  }
  function select(e: ChangeEvent<HTMLInputElement>, exported = false) {
    const selected = Array.from(e.target.files || []);
    e.target.value = "";
    if (!selected.length) return;
    if (!exported && (selected.length > 1 || selected[0].webkitRelativePath)) {
      action.run(async () => setPicker(inventory(selected)));
      return;
    }
    inspect(selected, exported);
  }
  function inspect(selected: File[], exported = false) {
    action.run(async () => {
      const result = await readSelection(selected, exported);
      setSkipped(picker ? picker.excluded + picker.large.length + picker.entries.length - result.project.files.length : result.skipped);
      setOriginal(result.project);
      change(result.project);
    });
  }
  const forbidden = data.runtime.local_blocker || (!can(data.user.role, "admin") && "Admin access is required to import source.");
  const commands = project?.proposal ? [project.proposal.command, ...(project.proposal.additional_commands || [])] : [];
  const profile = project?.proposal && proposedCheck(project.files, project.proposal.files);
  const missing = useMemo(() => project && !project.proposal ?
    omittedConfig(picker?.entries || original?.files || [], new Set(project.files.map(f => f.path))) : [],
    [project?.files, project?.proposal, picker?.entries, original]);
  const bytes = project ? byteSize(JSON.stringify({ ...project, trusted, request_id: id })) : 0;
  function submit() {
    if (!project || !trusted || forbidden) return;
    action.run(async () => {
      const result = await post<SnapshotResult>("/local/import", { ...project, trusted, request_id: id });
      await refresh();
      open(null);
      setScope(result.repository_id);
      notify(`Indexed ${result.files} files in ${result.name}.`);
      go(result.issue_id ? `issues/${result.issue_id}?tab=changes` : `repositories/${result.repository_id}`);
    });
  }
  const picking = picker && !project;
  return <Dialog title={picking ? "Select project files" : "Import code"} close={close} className={picking ? "import-dialog selecting" : "import-dialog"}>
    {forbidden ? <Notice tone="warning">{forbidden}</Notice> :
      picker && !project ? <SourcePicker inventory={picker} pending={action.pending} inspect={inspect}
        select={selected => { setPicker({ ...picker, selected }); action.clear(); }}
        back={() => { setPicker(null); action.clear(); }} /> :
      !project ? <>
      <p>Choose source you trust. Inspect the selection before it leaves your browser.</p>
      <input type="file" multiple hidden ref={files} aria-label="Source files" onChange={e => select(e)} />
      <input type="file" multiple hidden ref={folder} aria-label="Source folder" {...{ webkitdirectory: "" }} onChange={e => select(e)} />
      <input type="file" accept=".json" hidden ref={manifest} aria-label="CLI export" onChange={e => select(e, true)} />
      <div className="import-options">
        <Button icon={FolderOpen} onClick={() => folder.current?.click()}>Choose folder</Button>
        <Button icon={Files} onClick={() => files.current?.click()}>Choose files</Button>
      </div>
      <p className="quiet small">Up to 200 UTF-8 files, 100 KB each, 650 KB total. Folder selection preserves relative paths.
        Select a subset before preview. Hidden files, dependencies, build output and unsupported formats are skipped.</p>
      <section className="import-cli">
        <div className="spread">
          <h3><GitCompareArrows size={16} />Import from Git</h3>
          <div className="segments" role="group" aria-label="Change source">
            <button aria-pressed={source === "task"} onClick={() => setSource("task")}>New task</button>
            <button aria-pressed={source === "worktree"} onClick={() => setSource("worktree")}>Working tree</button>
            <button aria-pressed={source === "staged"} onClick={() => setSource("staged")}>Staged</button>
            <button aria-pressed={source === "branch"} onClick={() => setSource("branch")}>Branch</button>
          </div>
        </div>
        <p>From the RepoPilot directory, {source === "task" ?
          <>use your working copy as the starting point, including local changes to tracked files. Add a new test with <code>--with-untracked test_name.py</code>.</> :
          <>package up to five changed files. {source === "branch" ?
          <>Compare commits on your current branch since it diverged from <code>main</code>. Uncommitted edits stay out.</> :
          source === "staged" ? <>Compare the Git index with HEAD. Edits made after staging stay out.</> :
          <>Compare tracked files on disk with HEAD. Include a new test without staging it by adding <code>--with-untracked test_name.py</code>.</>}</>}</p>
        <pre>{cli}</pre>
        <p className="quiet small">For a monorepo, pass a project folder. Use <code>--projects</code> by itself to list sizes. Narrow the export with <code>--include</code> or <code>--exclude</code>.</p>
        <div className="actions">
          <CopyButton value={cli} label="Copy command" />
          <Button icon={Upload} onClick={() => manifest.current?.click()}>Choose JSON export</Button>
        </div>
      </section>
    </> : <>
      <label className="field">Project name<input value={project.name} disabled={action.pending} maxLength={80}
        onChange={e => change({ ...project, name: e.target.value })} /></label>
      {project.git_links && <Notice tone="info">
        These helpers are regular files in the sandbox. Their Git targets also stay read-only. To change the selection, export again.
        {Object.entries(project.git_links).map(([path, target]) => <p key={path}><code>{path} ← {target}</code></p>)}
      </Notice>}
      {!!project.omitted_config_count && <Notice tone="warning">The export skips {project.omitted_config_count} configuration {project.omitted_config_count === 1 ? "file" : "files"}. Test selection may differ from your checkout.</Notice>}
      {project.worktree_paths && <Notice tone="info">
        Start from <code>{project.base_sha?.slice(0, 10)}</code> with {project.worktree_paths.length} local {project.worktree_paths.length === 1 ? "edit" : "edits"} included.
        The first check will use these files.
      </Notice>}
      {project.proposal && <Notice tone="info"><strong>{project.proposal.title}</strong>
        <p>{project.proposal.files.length} changed · {project.proposal.added_paths?.length || 0} new</p>
        {profile && <p>Working directory · <code>{profile.directory === "." ? "Repository root" : profile.directory}</code></p>}
        {project.proposal.checkout && <p>{project.proposal.checkout === "staged" ? "Staged changes" : "Working tree"} against <code>{project.base_sha?.slice(0, 10)}</code></p>}
        {project.proposal.head_sha && <p>Exported range <code>{project.base_sha?.slice(0, 10)} → {project.proposal.head_sha.slice(0, 10)}</code></p>}
        Approve the exact edits separately after import.
      </Notice>}
      {project.proposal && <ReviewChecks values={commands} disabled={action.pending}
        change={values => change({ ...project, proposal: { ...project.proposal!, command: values[0], additional_commands: values.slice(1) } })} />}
      {project.proposal && profile && <PackageScripts commands={commands} info={packagePreview(project.files, project.proposal.files, profile.directory, commands)} />}
      {project.proposal && checkWarnings(project.proposal.files.map(item => item.path), commands)
        .map(text => <Notice key={text} tone="warning">{text}</Notice>)}
      {!!project.proposal?.omitted_manifests && <Notice tone="warning">
        The export excludes {project.proposal.omitted_manifests} project configuration {project.proposal.omitted_manifests === 1 ? "file" : "files"}.
        Check the test directory and included tests before approval.
      </Notice>}
      {!!project.proposal?.omitted_untracked && <Notice tone="warning">
        This export skips {project.proposal.omitted_untracked} untracked {project.proposal.omitted_untracked === 1 ? "file" : "files"}.
        To include a file, export again with <code>--with-untracked PATH</code>.
      </Notice>}
      {!!project.proposal?.excluded_changes && <Notice tone="warning">
        Partial review. The export excludes {project.proposal.excluded_changes} changed {project.proposal.excluded_changes === 1 ? "path" : "paths"}.
      </Notice>}
      {missing.length > 0 && <div className="pick-config">
        <span>Without <code>{missing[0]}</code>{missing.length > 1 && ` and ${missing.length - 1} more`}, different tests may run.</span>
        <button type="button" disabled={action.pending} onClick={() => {
          if (picker) {
            setPicker({ ...picker, selected: new Set([...picker.selected, ...missing]) });
            change(null);
          } else if (original) {
            setSkipped(skipped - missing.length);
            const files = original.files.filter(f => project.files.includes(f) || missing.includes(f.path));
            change({ ...project, files, base_sha: files.length === original.files.length ? original.base_sha : undefined,
              worktree_paths: files.length === original.files.length ? original.worktree_paths : undefined });
          }
        }}>{picker ? "Review selection with config" : "Restore config"}</button>
      </div>}
      <div className="spread"><strong>{project.files.length} original {project.files.length === 1 ? "file" : "files"}</strong><small>{Math.ceil(bytes / 1000)} KB payload
        {skipped > 0 && ` · ${skipped} skipped`}</small></div>
      <div className="import-list">
      {project.proposal?.files.filter(file => project.proposal?.added_paths?.includes(file.path)).map(file =>
        <div key={file.path}><details><summary><code>{file.path}</code><Badge tone="positive">{project.proposal?.untracked_paths?.includes(file.path) ? "Untracked" : "New"}</Badge></summary>
          <pre>{file.content}</pre></details></div>)}
      {project.files.map(file => {
        const edit = project.proposal?.files.find(f => file.path === f.path);
        return <div key={file.path}>
          <details><summary><code>{file.path}</code>{project.worktree_paths?.includes(file.path) && <Badge tone="info">Local edit</Badge>}{edit && <Badge tone="info">Edited</Badge>}</summary>
            <pre>{file.content}</pre>
            {edit && <><strong>Edited copy</strong><pre>{edit.content}</pre></>}
          </details>
          {!project.proposal && !project.git_links && <IconButton icon={X} disabled={action.pending} label={"Remove " + file.path} onClick={() => {
            if (picker) {
              const selected = new Set(picker.selected);
              selected.delete(file.path);
              setPicker({ ...picker, selected });
            }
            setSkipped(skipped + 1);
            change({ ...project, base_sha: undefined, worktree_paths: undefined, files: project.files.filter(f => f !== file) });
          }} />}
        </div>;
      })}</div>
      <label className="check"><input type="checkbox" checked={trusted} onChange={e => trust(e.target.checked)} />
        I trust this code and checked for secrets. Save a copy in this installation, accessible to workspace users.
      </label>
      {bytes > 1_000_000 && <Notice tone="warning">Reduce the export below 1 MB.</Notice>}
      <div className="actions end">
        <Button disabled={action.pending} variant="ghost" onClick={() => change(null)}>Back</Button>
        <Button variant="primary" icon={Upload} loading={action.pending}
          disabled={!trusted || !project.files.length || bytes > 1_000_000 || !/^[a-z0-9][a-z0-9._-]{0,79}$/i.test(project.name)}
          onClick={submit}>{project.proposal ? "Import for review" : "Import snapshot"}</Button>
      </div>
    </>}
    <ErrorBox error={action.error} />
  </Dialog>;
}
