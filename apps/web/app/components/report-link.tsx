import { ArrowUpRight, CircleDashed, Github, Gitlab, Mountain, Shapes, Slack } from "lucide-react";
import { names, reportSource, type Provider } from "../lib/reports";

export const reportIcons = {
  linear: CircleDashed, github: Github, gitlab: Gitlab, slack: Slack, jira: Shapes, sentry: Mountain,
};

export function SourceIcon({ provider, size = 15 }: { provider: Provider; size?: number }) {
  const Icon = reportIcons[provider];
  return <Icon size={size} aria-hidden />;
}

export function ReportLink({ url }: { url?: string | null }) {
  const source = reportSource(url);
  if (!source) return null;
  return <a className="text-link source-link" title={names[source.provider] + " · " + source.url}
    href={source.url} target="_blank" rel="noreferrer">
    <SourceIcon provider={source.provider} /><span>{source.label}</span><ArrowUpRight size={13} />
  </a>;
}
