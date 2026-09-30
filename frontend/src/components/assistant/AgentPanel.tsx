import clsx from 'clsx';
import { AlertTriangle, Check, ChevronDown, Clock3, CornerDownRight, Loader2, Minus, RotateCw, Shuffle, X } from 'lucide-react';
import { useState } from 'react';
import type { TraceEvent, TraceStatus } from '../../lib/ai';

const STEP_NODES = new Set(['context', 'execute_tools', 'human_approval', 'execute_action', 'verify', 'fallback']);

function StatusIcon({ status, className }: { status: TraceStatus; className?: string }) {
  const base = clsx('flex h-5 w-5 shrink-0 items-center justify-center rounded-full', className);
  switch (status) {
    case 'running':
      return <span className={clsx(base, 'bg-brand-50 text-brand-600')}><Loader2 className="h-3 w-3 animate-spin" /></span>;
    case 'retry':
      return <span className={clsx(base, 'bg-amber-50 text-amber-600')}><RotateCw className="h-3 w-3 animate-spin" /></span>;
    case 'fallback':
      return <span className={clsx(base, 'bg-amber-50 text-amber-600')}><Shuffle className="h-3 w-3" /></span>;
    case 'ok':
      return <span className={clsx(base, 'bg-emerald-50 text-emerald-600')}><Check className="h-3 w-3" strokeWidth={3} /></span>;
    case 'error':
      return <span className={clsx(base, 'bg-rose-50 text-rose-600')}><X className="h-3 w-3" strokeWidth={3} /></span>;
    case 'warning':
      return <span className={clsx(base, 'bg-amber-50 text-amber-600')}><AlertTriangle className="h-3 w-3" /></span>;
    case 'waiting':
      return <span className={clsx(base, 'bg-violet-50 text-violet-600')}><Clock3 className="h-3 w-3" /></span>;
    default:
      return <span className={clsx(base, 'bg-slate-100 text-slate-400')}><Minus className="h-3 w-3" /></span>;
  }
}

const ms = (n?: number) => (n == null ? '' : n < 1000 ? `${n} ms` : `${(n / 1000).toFixed(1)} s`);

function TransportTag({ ev }: { ev: TraceEvent }) {
  if (!ev.transport || ev.transport === 'none') return null;
  return (
    <span
      title={ev.fallback ? 'MCP was unavailable; the REST API was used instead' : ev.transport === 'mcp' ? 'Called through the LeaveDesk MCP server' : 'Called the LeaveDesk REST API directly'}
      className={clsx('rounded px-1 py-px text-[9px] font-bold uppercase tracking-wide ring-1 ring-inset',
        ev.fallback ? 'bg-amber-50 text-amber-700 ring-amber-600/20' : 'bg-slate-50 text-slate-500 ring-slate-300/60')}
    >
      {ev.transport === 'mcp' ? 'MCP' : 'REST'}{ev.fallback && ' ↩'}
    </span>
  );
}

/** The concise checklist: context, each LeaveDesk call, approval, execution, verification. */
export function AgentActivity({ events, running }: { events: TraceEvent[]; running: boolean }) {
  const steps = events.filter((e) => STEP_NODES.has(e.node));
  const current = running ? [...events].reverse().find((e) => e.status === 'running') : undefined;
  if (!events.length) {
    return <p className="px-1 py-4 text-center text-xs text-slate-400">Steps the assistant takes will appear here.</p>;
  }
  return (
    <div>
      <ul className="space-y-2">
        {steps.map((e) => (
          <li key={e.id} className="flex items-start gap-2.5">
            <StatusIcon status={e.status} className="mt-0.5" />
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-1.5">
                <span className="truncate text-[13px] font-medium text-slate-800">{e.label}</span>
                <TransportTag ev={e} />
                {(e.attempts ?? 1) > 1 && <span className="text-[10px] font-medium text-amber-600">×{e.attempts}</span>}
              </div>
              {e.summary && <div className={clsx('text-xs', e.status === 'error' ? 'text-rose-600' : 'text-slate-500')}>{e.summary}</div>}
            </div>
            <span className="shrink-0 pt-0.5 text-[10px] tabular-nums text-slate-400">{ms(e.duration_ms)}</span>
          </li>
        ))}
      </ul>
      {current && !STEP_NODES.has(current.node) && (
        <div className="mt-3 flex items-center gap-2 rounded-lg bg-brand-50/60 px-2.5 py-1.5 text-xs text-brand-700">
          <Loader2 className="h-3 w-3 animate-spin" /> {current.label}…
        </div>
      )}
    </div>
  );
}

/** Full node-by-node trace: what ran, with which tool and transport, the outcome and the time taken. */
export function AgentTrace({ events }: { events: TraceEvent[] }) {
  const [open, setOpen] = useState<Record<string, boolean>>({});
  if (!events.length) return <p className="px-1 py-4 text-center text-xs text-slate-400">No trace yet.</p>;
  const total = events.reduce((s, e) => s + (e.duration_ms ?? 0), 0);
  return (
    <div>
      <div className="mb-2 flex justify-between text-[11px] text-slate-400">
        <span>{events.length} steps</span>
        <span>{ms(total)} in steps</span>
      </div>
      <ol className="relative space-y-1 before:absolute before:bottom-2 before:left-[9px] before:top-2 before:w-px before:bg-slate-200">
        {events.map((e) => {
          const nested = e.node === 'execute_tools' || e.node === 'fallback';
          const hasMore = !!(e.notes?.length || e.tool);
          return (
            <li key={e.id} className={clsx('relative', nested && 'pl-5')}>
              <button
                type="button"
                onClick={() => hasMore && setOpen((o) => ({ ...o, [e.id]: !o[e.id] }))}
                className={clsx('flex w-full items-start gap-2 rounded-lg px-0 py-1 text-left', hasMore && 'hover:bg-slate-50')}
              >
                {nested ? <CornerDownRight className="absolute left-1 top-2 h-3 w-3 text-slate-300" /> : null}
                <StatusIcon status={e.status} className="relative bg-white ring-2 ring-white" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-center gap-1.5">
                    <span className={clsx('truncate text-xs', nested ? 'text-slate-700' : 'font-semibold text-slate-800')}>{e.label}</span>
                    <TransportTag ev={e} />
                    {hasMore && <ChevronDown className={clsx('h-3 w-3 text-slate-400 transition', open[e.id] && 'rotate-180')} />}
                  </div>
                  {e.summary && <div className="line-clamp-2 text-[11px] text-slate-500">{e.summary}</div>}
                </div>
                <span className="shrink-0 pt-0.5 text-[10px] tabular-nums text-slate-400">{ms(e.duration_ms)}</span>
              </button>
              {open[e.id] && (
                <div className="mb-1 ml-7 space-y-0.5 rounded-lg bg-slate-50 px-2.5 py-1.5 font-mono text-[10px] text-slate-500">
                  {e.tool && <div>tool: {e.tool}</div>}
                  {e.transport && <div>transport: {e.transport}{e.fallback ? ' (fallback from MCP)' : ''}</div>}
                  {(e.attempts ?? 1) > 1 && <div>attempts: {e.attempts}</div>}
                  {e.notes?.map((n, i) => <div key={i}>• {n}</div>)}
                </div>
              )}
            </li>
          );
        })}
      </ol>
    </div>
  );
}
