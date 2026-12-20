"use client";

import { AlertCircle, Check, ChevronLeft, ChevronRight, Copy, LoaderCircle, X, type LucideIcon } from "lucide-react";
import { type ButtonHTMLAttributes, type ReactNode, useEffect, useId, useRef, useState } from "react";
import { errorMessage } from "../../lib/http";
import { formatDate, since, states, type Tone } from "../lib/workspace";
import type { TaskStatus } from "../../lib/api";

export function Button({ icon: Icon, loading, variant = "default", className = "", children, ...props }:
  ButtonHTMLAttributes<HTMLButtonElement> & { icon?: LucideIcon; loading?: boolean; variant?: "default" | "primary" | "ghost" | "danger" | "soft" }) {
  return <button type="button" {...props} disabled={props.disabled || loading}
    className={`btn ${variant} ${className}`} aria-busy={loading || undefined}>
    {loading ? <Spinner /> : Icon && <Icon size={15} />}{children}
  </button>;
}

export function IconButton({ icon, label, ...props }: { icon: LucideIcon; label: string } & ButtonHTMLAttributes<HTMLButtonElement>) {
  return <Button icon={icon} variant="ghost" aria-label={label} title={label} {...props} className={"icon-btn " + (props.className ?? "")} />;
}

export function Spinner() {
  return <LoaderCircle size={15} aria-hidden className="spin" />;
}

export function Loading({ children = "Loading…" }: { children?: ReactNode }) {
  return <div className="loading" role="status"><Spinner />{children}</div>;
}

export function Notice({ children, tone = "muted", action }: { children: ReactNode; tone?: Tone; action?: ReactNode }) {
  return <div className={`notice ${tone}`} role={tone === "danger" ? "alert" : "status"}>
    {tone === "danger" || tone === "warning" ? <AlertCircle size={16} /> : null}
    <div>{children}</div>{action}
  </div>;
}

export function ErrorBox({ error, retry }: { error?: unknown; retry?: () => unknown }) {
  if (!error) return null;
  return <Notice tone="danger" action={retry && <Button onClick={() => retry()}>Retry</Button>}>
    {typeof error === "string" ? error : errorMessage(error)}
  </Notice>;
}

export function Empty({ icon: Icon, title, children, action }: { icon?: LucideIcon; title: string; children?: ReactNode; action?: ReactNode }) {
  return <div className="empty">{Icon && <Icon size={28} strokeWidth={1.4} />}<h2>{title}</h2>
    {children && <p>{children}</p>}{action}</div>;
}

export function Badge({ children, tone = "muted", dot = false }: { children: ReactNode; tone?: Tone; dot?: boolean }) {
  return <span className={`badge ${tone}`}>{dot && <i className="dot" />}{children}</span>;
}

export function Status({ status }: { status: TaskStatus }) {
  return <Badge tone={states[status]?.tone} dot>{states[status]?.label ?? status}</Badge>;
}

export function Title({ title, description, actions }: { title: string; description?: ReactNode; actions?: ReactNode }) {
  return <header className="title"><div><h1>{title}</h1>{description && <p>{description}</p>}</div>
    {actions && <div className="actions">{actions}</div>}</header>;
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd aria-hidden>{children}</kbd>;
}

export function Relative({ date, now }: { date: string; now: number }) {
  return <time dateTime={date} title={formatDate(date)} suppressHydrationWarning>{since(date, now)}</time>;
}

export function Dialog({ title, children, close, className = "" }: {
  title: string; children: ReactNode; close: () => void; className?: string;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const node = ref.current!;
    node.showModal();
    node.querySelector<HTMLElement>("[data-autofocus]")?.focus();
    return () => node.close();
  }, []);
  return <dialog ref={ref} aria-labelledby={id} onCancel={e => { e.preventDefault(); close(); }}
    onClick={e => { if (e.target === ref.current) close(); }} className={className}>
    <div className="dialog-body">
      <header><h2 id={id}>{title}</h2><IconButton icon={X} label="Close" onClick={close} /></header>
      {children}
    </div>
  </dialog>;
}

export function CopyButton({ value, label = "Copy", compact = false }: { value: string; label?: string; compact?: boolean }) {
  const [state, setState] = useState("");
  useEffect(() => {
    if (!state) return;
    const timer = setTimeout(() => setState(""), 2100);
    return () => clearTimeout(timer);
  }, [state]);
  return <Button className={compact ? "icon-btn" : ""} aria-label={state || label} title={state || label}
    variant="ghost" icon={state === "Copied" ? Check : Copy} onClick={async () => {
      try { await navigator.clipboard.writeText(value); setState("Copied"); }
      catch { setState("Copy unavailable"); }
    }}>{(!compact || state === "Copy unavailable") && (state || label)}</Button>;
}

export function Pager({ offset, total, limit, change }: { offset: number; total: number; limit: number; change: (page: number) => void }) {
  if (!offset && total <= limit) return null;
  return <div className="pager">
    <span>{Math.min(offset + 1, total)}–{Math.min(total, offset + limit)} of {total}</span>
    <IconButton icon={ChevronLeft} label="Previous page" disabled={!offset} onClick={() => change(Math.max(0, offset - limit))} />
    <IconButton icon={ChevronRight} label="Next page" disabled={offset + limit >= total} onClick={() => change(offset + limit)} />
  </div>;
}
