import { useState } from "react";
import { Github, LockKeyhole, Search } from "lucide-react";
import { post } from "../../lib/http";
import { useAction, useResource, useWorkspace } from "../data";
import { go, repositoryName } from "../lib/workspace";
import { Button, Dialog, ErrorBox, Loading, Notice } from "./ui";

type Candidate = { id: number; full_name: string; default_branch: string; private: boolean; archived: boolean; disabled: boolean };
type List = { page: number; total_count: number; more: boolean; repositories: Candidate[] };

export function GitHubPicker({ label = "Add from GitHub" }: { label?: string }) {
  const { data, refresh, notify } = useWorkspace();
  const [page, selectPage] = useState(0);
  const [filter, setFilter] = useState("");
  const result = useResource<List>(page ? "/installations/available?page=" + page : null,
    { revalidateOnFocus: false, shouldRetryOnError: false });
  const action = useAction();
  if (data.user.role !== "owner") return <a href="#settings/github" className="btn"><Github size={15} />GitHub settings</a>;
  const rows = result.data?.repositories.filter(repo => repo.full_name.toLowerCase().includes(filter.trim().toLowerCase()));
  function show(n: number) {
    selectPage(n);
    setFilter("");
    action.clear();
  }
  function connect(candidate: Candidate) {
    void action.run(async () => {
      const response = await post<{ repository_id: string }>("/installations/connect", {
        page, github_id: candidate.id, full_name: candidate.full_name,
      });
      await refresh("/installations");
      selectPage(0);
      go("repositories/" + response.repository_id);
      notify("Repository connected. Fetch source when you’re ready.");
    });
  }
  return <>
    <Button icon={Github} onClick={() => show(1)}>{label}</Button>
    {!!page && <Dialog title="GitHub repositories" close={() => !action.pending && show(0)}>
      <p>Choose a repository available to your GitHub App. You’ll decide when to fetch source. Connecting adds the repository to this workspace.</p>
      {result.isLoading && <Loading>Checking GitHub access…</Loading>}
      <ErrorBox error={result.error} retry={() => result.mutate()} />
      {result.data && <>
        {result.data.repositories.length > 5 && <label className="search-box"><Search size={14} />
          <input data-autofocus type="search" placeholder="Filter this page…" aria-label="Filter GitHub repositories"
            value={filter} onChange={event => setFilter(event.target.value)} /></label>}
        {!rows?.length && <Notice>{filter ? "No matches on this page." : "This installation has no available repositories."}</Notice>}
        {!!rows?.length && <div className="github-candidates">
          {rows.map(repo => {
            const known = data.repositories.find(r => r.acquirable && repositoryName(r).toLowerCase() === repo.full_name.toLowerCase());
            return <div key={repo.id}>
              {repo.private ? <LockKeyhole aria-label="Private" size={15} /> : <Github aria-label="Public" size={15} />}
              <span className="identity"><strong>{repo.full_name}</strong><small>{repo.default_branch}
                {repo.archived && " · Archived"}{repo.disabled && " · Disabled"}</small></span>
              {known ? <a className="btn" href={"#repositories/" + known.id} onClick={() => show(0)}>Open</a> :
                <Button disabled={action.pending || repo.disabled} onClick={() => connect(repo)}>Connect</Button>}
            </div>;
          })}
        </div>}
        <div className="spread">
          <small>{result.data.total_count} available · Page {page}</small>
          {(page > 1 || result.data.more) && <div className="actions">
            <Button disabled={page === 1 || action.pending} onClick={() => show(page - 1)}>Previous</Button>
            <Button disabled={!result.data.more || action.pending} onClick={() => show(page + 1)}>Next</Button>
          </div>}
        </div>
      </>}
      <ErrorBox error={action.error} />
      <div className="spread">
        <a href="#settings/github" className="text-link" onClick={() => show(0)}>Configure GitHub App</a>
        {action.pending && <span role="status">Confirming access…</span>}
      </div>
    </Dialog>}
  </>;
}
