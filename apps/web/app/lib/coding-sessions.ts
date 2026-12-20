export type Session = {
  session: string; task: string; plan: string | null; version: number | null;
  client: "codex" | "claude"; proposing: boolean;
  status: "running" | "quiet" | "failed" | "no_proposal" | "incomplete" | "finished" | "proposed";
  calls: Record<string, number>; last_tool: string | null;
  proposal_run?: string | null;
  proposal: string | null; proposal_version: number | null;
  started_at: string; updated_at: string;
  title?: string; repository?: string;
};

const toolNames: Record<string, string> = {
  task_status: "Read task", check_results: "Read checks", read_failure: "Read failure excerpt",
  read_lines: "Read file lines", propose_lines: "Submitted edits",
};

export function sessionLabel(s: Session) {
  if (s.status === "failed") return s.proposal ? "CLI failed after submission" : "CLI failed";
  if (s.status === "quiet") return "Connection quiet";
  if (s.proposal) return "Submitted v" + s.proposal_version;
  if (s.status === "running") return s.last_tool ? toolNames[s.last_tool] || "Connected" : "Starting";
  if (s.status === "no_proposal") return "No proposal returned";
  if (s.status === "incomplete") return "Unconfirmed summary";
  return "Read checks";
}

export function sessionTools(s: Session) {
  return Object.entries(toolNames).filter(([name]) => s.calls[name]).map(([name, label]) =>
    label + (s.calls[name] > 1 ? " ×" + s.calls[name] : ""));
}

export function sessionHint(s: Session) {
  if (s.proposal && s.status === "failed") return "The proposal was saved before the client stopped. Inspect it before retrying.";
  if (s.status === "quiet") return "The launcher stopped reporting. Check your terminal before starting another session.";
  if (s.status === "failed") return "Check the CLI output and test the connection before retrying.";
  if (s.status === "no_proposal") return "The client exited without submitting edits. See the response in your terminal.";
  if (s.status === "incomplete") return "The client did not read both the task and its checks.";
  if (s.status === "running" && !s.proposal) return "Stop with Ctrl+C in the terminal that started this session.";
  return "";
}

export function sessionPoll(items: Session[] = [], watching = false) {
  if (watching || items.some(s => s.status === "running")) return 2500;
  return 15000;
}
