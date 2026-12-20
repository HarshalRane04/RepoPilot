import { Terminal, X } from "lucide-react";
import type { PackagePreview } from "../../lib/api";
import { checks, npmEvents, validChecks } from "../lib/import";

export function ReviewChecks({ values, disabled, change }: {
  values: string[]; disabled: boolean; change: (values: string[]) => void;
}) {
  return <fieldset className="review-commands" disabled={disabled}>
    <legend><Terminal size={13} /> Checks after approval</legend>
    <div>
      {(values.length ? values : [""]).map((value, i) => (
        <div className="review-command" key={i}>
          <select aria-label={i ? "Check command " + (i + 1) : "Check command"} value={value}
            onChange={event => {
              const next = [...values];
              next[i] = event.target.value;
              change(next);
            }}>
            {!value && <option value="" disabled>Choose a check…</option>}
            {checks.map(option => <option key={option} disabled={!validChecks([...values.filter((_, j) => i !== j), option])}>
              {option}
            </option>)}
          </select>
          {values.length > 1 && <button type="button" aria-label={"Remove " + value} title={"Remove " + value}
            onClick={() => change(values.filter((_, j) => i !== j))}><X size={13} /></button>}
        </div>
      ))}
      {values.length > 0 && values.length < 3 &&
        <select className="another-check" aria-label="Add check" value="" onChange={event => change([...values, event.target.value])}>
          <option value="" disabled>＋ Add check</option>
          {checks.filter(command => validChecks([...values, command])).map(option => <option key={option}>{option}</option>)}
        </select>}
    </div>
    {values.length > 1 && <small>Checks run in order on separate copies. The first failure stops the run.</small>}
  </fieldset>;
}

// Display package data as text. No shell expansion or execution takes place here.
export function PackageScripts({ info, commands }: { info?: PackagePreview | null; commands: string[] }) {
  const events = npmEvents(commands);
  if (!info || !events.length) return null;
  return <section className="package-commands" aria-label="npm scripts">
    <div><Terminal size={13} /><code>{info.path}</code>{info.changed && <strong>Edited</strong>}</div>
    {info.state === "missing" ? <p>Missing package file. Include it in this directory or change the selected check.</p> :
      info.state === "invalid" ? <p>Cannot read the scripts. Check the package JSON before running.</p> :
      <dl>{events.flatMap(name => ["pre" + name, name, "post" + name].map(key => {
        const value = info.scripts[key];
        if (value === undefined && key !== name) return null;
        return <div key={key}><dt>{key}</dt>
          <dd>{value === undefined ? <span>Missing script. Choose another check or add the script.</span> :
            value === null ? <span>Long script. Inspect it in the package file before approval.</span> :
              <code>{value.replace(/[\u0000-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2066-\u2069]/g,
                c => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"))}</code>}</dd></div>;
      }))}</dl>}
  </section>;
}
