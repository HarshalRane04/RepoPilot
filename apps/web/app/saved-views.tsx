import { Activity, Bookmark, BookmarkPlus, Check, Inbox, Pencil, Trash2 } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useWorkspace } from "./data";
import { filters, repositoryFor, repositoryLabel } from "./lib/workspace";
import { nameLimit, namedView, sameFilters, viewLink, type SavedView, type ViewSettings } from "./lib/views";
import { useSavedViews } from "./use-saved-views";
import { Button, Dialog, ErrorBox, IconButton } from "./components/ui";

type Mode = { action: "rename" | "remove"; item: SavedView };

export function openView(item: SavedView) {
  const href = viewLink(item);
  if (window.location.hash === href) window.dispatchEvent(new Event("pilot:restore-view"));
  else window.location.hash = href;
}

export function ViewButton({ settings }: { settings?: ViewSettings }) {
  const { route } = useWorkspace();
  const { views } = useSavedViews();
  const [show, setShow] = useState(false);
  const active = views.find(v => v.id === route.params.get("saved"));
  const exact = settings && views.find(v => sameFilters(v, settings));
  return <>
    <button className="view-trigger" type="button" aria-haspopup="dialog" aria-label="Saved views"
      title={exact ? "Saved as " + exact.name : "Save or open a view"}
      onClick={() => setShow(true)}>
      <Bookmark size={15} fill={exact ? "currentColor" : "none"} />
      <span>Views</span>
    </button>
    {show && <ViewDialog settings={settings} active={active} close={() => setShow(false)} />}
  </>;
}

function ViewDialog({ settings, active, close }: { settings?: ViewSettings; active?: SavedView; close: () => void }) {
  const { data, notify } = useWorkspace();
  const { views, save, remove } = useSavedViews();
  const [edit, setEdit] = useState<Mode>();
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const exact = settings && views.find(v => sameFilters(v, settings) && (!settings.agents || settings.compare || settings.selected === v.selected));
  const canUpdate = !!active && !!settings && active.id !== exact?.id;
  function describe(view: ViewSettings) {
    const repo = repositoryFor(data.repositories, view.repository);
    const scope = !view.repository ? "All repositories" : repo ? repositoryLabel(repo, data.repositories) : "Repository unavailable";
    return [
      view.agents ? view.compare ? "Agents · Compare" : "Agents · Focus" : "Inbox",
      scope, filters[view.view], view.query.trim() && "“" + view.query.trim() + "”",
      view.agents && !view.compare && view.selected ? "Selected task" : "",
    ].filter(Boolean).join(" · ");
  }

  function mode(next?: Mode) {
    setEdit(next);
    setName(next?.item.name || "");
    setError("");
  }

  function update(change: () => void) {
    setError("");
    try { change(); } catch (e) { setError(e instanceof Error ? e.message : "Couldn’t save this view."); }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    update(() => {
      if (edit) {
        const current = views.find(v => v.id === edit.item.id);
        if (!current || JSON.stringify(current) !== JSON.stringify(edit.item)) {
          throw new Error("This view changed in another tab. Choose it again.");
        }
        if (edit.action === "rename") save(namedView(name, current, current.id));
        else {
          remove(current.id);
          if (active?.id === current.id) {
            close();
            window.location.hash = current.agents ? "agent-runs" : "issues";
          }
        }
        mode();
      } else if (settings) {
        const item = namedView(name, settings);
        save(item);
        close();
        openView(item);
        notify("Saved “" + item.name + "”");
      }
    });
  }

  return <Dialog title={edit ? edit.action === "remove" ? "Remove saved view?" : "Rename view" : "Saved views"}
    close={close} className="views-dialog">
    {edit ? <form className="view-form" onSubmit={submit}>
      {edit.action === "rename" ? <label>View name
        <input data-autofocus value={name} required maxLength={nameLimit} onChange={e => setName(e.target.value)} /></label> :
        <p>“{edit.item.name}” will be removed from this browser. All tasks will stay in place.</p>}
      <ErrorBox error={error} />
      <div className="actions">
        <Button onClick={() => mode()}>Cancel</Button>
        <Button variant={edit.action === "remove" ? "danger" : "primary"} type="submit">
          {edit.action === "remove" ? "Remove view" : "Rename"}
        </Button>
      </div>
    </form> : <>
      {settings && <form className="view-form" onSubmit={submit}>
        <div>
          <h3>{exact ? "Saved as “" + exact.name + "”" : "Current view"}</h3>
          <p>{describe(settings)}</p>
        </div>
        {!exact && <div className="view-create">
          <input data-autofocus aria-label="View name" value={name} required maxLength={nameLimit}
            placeholder="Name this view" onChange={e => setName(e.target.value)} />
          <Button type="submit" variant="primary" icon={BookmarkPlus} disabled={!name.trim()}>Save view</Button>
        </div>}
        {canUpdate && <Button onClick={() => update(() => {
          save(namedView(active.name, settings, active.id));
          close();
          notify("Updated “" + active.name + "”");
        })}>Update “{active.name}” with current filters</Button>}
        <ErrorBox error={error} />
      </form>}
      {!!views.length && <ul className="view-list">
        {views.map(item => {
          const Icon = item.agents ? Activity : Inbox;
          const missing = !!item.repository && !repositoryFor(data.repositories, item.repository);
          return <li key={item.id}>
            <button type="button" onClick={() => { close(); openView(item); }} disabled={missing}>
              <Icon size={16} /><span>{item.name}<small>{describe(item)}</small></span>
              {exact?.id === item.id && <Check size={14} aria-label="Current view" />}
            </button>
            <IconButton label={"Rename " + item.name} icon={Pencil} onClick={() => mode({ action: "rename", item })} />
            <IconButton label={"Remove " + item.name} icon={Trash2} onClick={() => mode({ action: "remove", item })} />
          </li>;
        })}
      </ul>}
      <small className="quiet">Views save your filters and search text in this browser for {data.user.username}. Open one from the sidebar or workspace search.</small>
    </>}
  </Dialog>;
}
