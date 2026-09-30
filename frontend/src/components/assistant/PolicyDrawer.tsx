import clsx from 'clsx';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, BookOpen, FileText, Upload, X } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { api } from '../../lib/api';
import { useMe } from '../../lib/auth';
import type { PolicyDocument, PolicySummary } from '../../lib/ai';
import { useToast } from '../../lib/toast';
import { Badge, Button, CountryTag, ErrorNote, Modal, Spinner } from '../ui';
import Markdown from './Markdown';

export interface PolicyTarget {
  docId: string;
  section?: string;
}

/** Side drawer: the policy library, and the source document of a citation with its section highlighted. */
export default function PolicyDrawer({ open, target, onClose, onOpenDoc }: {
  open: boolean;
  target: PolicyTarget | null;
  onClose: () => void;
  onOpenDoc: (t: PolicyTarget | null) => void;
}) {
  const me = useMe();
  const [uploading, setUploading] = useState(false);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);
  if (!open) return null;
  // Portalled to <body>: the page's animated <main> would otherwise offset a fixed overlay.
  return createPortal(
    <div className="fixed inset-0 z-50 flex justify-end bg-slate-900/30 backdrop-blur-[1px]" onMouseDown={onClose}>
      <aside
        className="flex h-full w-full max-w-xl animate-fade-up flex-col bg-white shadow-pop"
        onMouseDown={(e) => e.stopPropagation()}
        aria-label="HR policy documents"
      >
        <header className="flex items-center gap-2 border-b border-slate-100 px-5 py-3.5">
          {target && (
            <button className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-100" onClick={() => onOpenDoc(null)} aria-label="Back to library">
              <ArrowLeft className="h-4 w-4" />
            </button>
          )}
          <BookOpen className="h-4 w-4 text-brand-600" />
          <h3 className="flex-1 text-[15px] font-semibold text-slate-900">{target ? 'Policy source' : 'HR policy library'}</h3>
          {!target && me.is_hr && (
            <Button size="sm" variant="soft" onClick={() => setUploading(true)}>
              <Upload className="h-3.5 w-3.5" /> Add policy
            </Button>
          )}
          <button className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600" onClick={onClose} aria-label="Close">
            <X className="h-5 w-5" />
          </button>
        </header>
        <div className="flex-1 overflow-y-auto">{target ? <PolicyView target={target} /> : <Library onOpen={onOpenDoc} />}</div>
      </aside>
      <UploadModal open={uploading} onClose={() => setUploading(false)} />
    </div>,
    document.body,
  );
}

function Library({ onOpen }: { onOpen: (t: PolicyTarget) => void }) {
  const q = useQuery({ queryKey: ['ai', 'policies'], queryFn: () => api.get<PolicySummary[]>('/v1/ai/policies') });
  if (q.isLoading) return <Spinner />;
  if (q.error) return <div className="p-5"><ErrorNote error={q.error} /></div>;
  const docs = [...(q.data ?? [])].sort((a, b) => Number(b.applies_to_me) - Number(a.applies_to_me) || a.title.localeCompare(b.title));
  return (
    <div className="divide-y divide-slate-100">
      <p className="px-5 py-3 text-xs text-slate-500">The assistant answers policy questions only from these documents and cites the section it used.</p>
      {docs.map((d) => (
        <button key={d.id} onClick={() => onOpen({ docId: d.id })} className="flex w-full items-center gap-3 px-5 py-3 text-left hover:bg-slate-50">
          <FileText className={clsx('h-4 w-4 shrink-0', d.applies_to_me ? 'text-brand-500' : 'text-slate-300')} />
          <div className="min-w-0 flex-1">
            <div className="truncate text-sm font-medium text-slate-800">{d.title}</div>
            <div className="text-[11px] text-slate-500">v{d.version || '—'} · effective {d.effective || '—'}</div>
          </div>
          <div className="flex shrink-0 gap-1">
            {d.countries.includes('ALL') ? <Badge>All countries</Badge> : d.countries.map((c) => <CountryTag key={c} code={c} />)}
            {d.source === 'uploaded' && <Badge className="bg-violet-50 text-violet-700 ring-violet-600/15">Uploaded</Badge>}
          </div>
        </button>
      ))}
    </div>
  );
}

function PolicyView({ target }: { target: PolicyTarget }) {
  const q = useQuery({ queryKey: ['ai', 'policy', target.docId], queryFn: () => api.get<PolicyDocument>(`/v1/ai/policies/${target.docId}`) });
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!q.data || !target.section) return;
    // Scroll only the drawer (scrollIntoView would also scroll the page behind it).
    const el = ref.current?.querySelector<HTMLElement>(`[data-section="${CSS.escape(target.section)}"]`);
    const scroller = ref.current?.parentElement;
    if (el && scroller) scroller.scrollTo({ top: Math.max(0, el.offsetTop - scroller.clientHeight / 3), behavior: 'smooth' });
  }, [q.data, target.section]);
  if (q.isLoading) return <Spinner />;
  if (q.error || !q.data) return <div className="p-5"><ErrorNote error={q.error ?? 'Not found'} /></div>;
  const d = q.data;
  return (
    <div ref={ref} className="relative px-6 py-5">
      <h2 className="text-xl font-bold text-slate-900">{d.title}</h2>
      <div className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-500">
        <span>Version {d.version || '—'}</span>
        <span>· Effective {d.effective || '—'}</span>
        {d.countries.includes('ALL') ? <Badge>All countries</Badge> : d.countries.map((c) => <CountryTag key={c} code={c} />)}
      </div>
      {d.preamble && <div className="mt-4 rounded-xl bg-amber-50/60 px-3 py-2 text-xs text-amber-800">{d.preamble.replace(/^>\s?/gm, '')}</div>}
      <div className="mt-5 space-y-4">
        {d.sections.map((s) => {
          const hit = !!target.section && (s.number === target.section || s.heading === target.section);
          return (
            <section
              key={s.anchor}
              data-section={s.number || s.heading}
              className={clsx('rounded-xl transition', hit && 'bg-brand-50/70 px-3 py-2.5 ring-2 ring-brand-200', s.level === 3 && !hit && 'pl-3')}
            >
              <h4 className={clsx('font-display font-semibold text-slate-900', s.level === 2 ? 'text-[15px]' : 'text-sm')}>
                {s.number && <span className="mr-1.5 text-slate-400">{s.number}</span>}
                {s.heading}
                {!s.countries.includes('ALL') && <span className="ml-2 inline-flex gap-1 align-middle">{s.countries.map((c) => <CountryTag key={c} code={c} />)}</span>}
                {hit && <Badge className="ml-2 bg-brand-600 text-white ring-0">Cited</Badge>}
              </h4>
              {s.markdown && <Markdown text={s.markdown} className="mt-1 space-y-2 text-[13px] leading-relaxed text-slate-600" />}
            </section>
          );
        })}
      </div>
    </div>
  );
}

const TEMPLATE = `---
title: Remote Work Policy
version: 2026.1
effective: 2026-01-01
countries: ALL
leave_types:
---
# Remote Work Policy

## 1. Scope

Who this policy applies to.

## 2. Rules

### 2.1 India
<!-- countries: IN -->

Country-specific rule.
`;

function UploadModal({ open, onClose }: { open: boolean; onClose: () => void }) {
  const [id, setId] = useState('remote-work-policy');
  const [markdown, setMarkdown] = useState(TEMPLATE);
  const qc = useQueryClient();
  const toast = useToast();
  const save = useMutation({
    mutationFn: () => api.put<{ chunks?: number }>(`/v1/ai/policies/${id}`, { markdown }),
    onSuccess: () => {
      toast.success('Policy saved and indexed');
      void qc.invalidateQueries({ queryKey: ['ai'] });
      onClose();
    },
  });
  return (
    <Modal
      open={open}
      onClose={onClose}
      wide
      title="Add or replace a policy"
      footer={
        <>
          <Button variant="secondary" onClick={onClose}>Cancel</Button>
          <Button loading={save.isPending} onClick={() => save.mutate()}>Save & index</Button>
        </>
      }
    >
      <div className="space-y-3">
        <p className="text-sm text-slate-500">
          Markdown with numbered <code>##</code> / <code>###</code> sections. A section can be limited to countries with
          {' '}<code>&lt;!-- countries: IN --&gt;</code>. Using the id of a built-in document replaces it.
        </p>
        <label className="block">
          <span className="label">Document id</span>
          <input className="input" value={id} onChange={(e) => setId(e.target.value.toLowerCase())} />
        </label>
        <textarea className="input h-72 font-mono text-xs" value={markdown} onChange={(e) => setMarkdown(e.target.value)} spellCheck={false} />
        <ErrorNote error={save.error} />
      </div>
    </Modal>
  );
}
