import clsx from 'clsx';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Activity, ArrowUp, BookOpen, FileText, History, ListTree, MessageSquarePlus, Sparkles, Trash2 } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import AnswerCards from '../components/assistant/AnswerCards';
import { AgentActivity, AgentTrace } from '../components/assistant/AgentPanel';
import ApprovalCard, { type ApprovalState } from '../components/assistant/ApprovalCard';
import Markdown from '../components/assistant/Markdown';
import PolicyDrawer, { type PolicyTarget } from '../components/assistant/PolicyDrawer';
import { Avatar, Badge, Button, Card, PageHeader, Tabs } from '../components/ui';
import { ai, type AIStatus, type ChatMessage, type Citation, type Conversation, type ConversationSummary, type PendingAction, type StreamEvent, type TraceEvent } from '../lib/ai';
import { api, ApiError } from '../lib/api';
import { useMe } from '../lib/auth';
import { fromNow } from '../lib/format';
import { useToast } from '../lib/toast';

const CONV_KEY = 'leavedesk.ai.conversation';
const readConv = () => {
  try {
    return localStorage.getItem(CONV_KEY);
  } catch {
    return null;
  }
};
const writeConv = (id: string | null) => {
  try {
    if (id) localStorage.setItem(CONV_KEY, id);
    else localStorage.removeItem(CONV_KEY);
  } catch {
    /* storage unavailable */
  }
};

let localId = 0;
const localMessage = (role: ChatMessage['role'], content: string, extra: Partial<ChatMessage> = {}): ChatMessage => ({
  id: `local-${++localId}`,
  role,
  content,
  ts: new Date().toISOString(),
  ...extra,
});

export default function Assistant() {
  const me = useMe();
  const toast = useToast();
  const qc = useQueryClient();
  const [conversationId, setConversationId] = useState<string | null>(readConv);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [pending, setPending] = useState<PendingAction | null>(null);
  const [cardStates, setCardStates] = useState<Record<string, ApprovalState>>({});
  const [liveTrace, setLiveTrace] = useState<TraceEvent[]>([]);
  const [streamText, setStreamText] = useState('');
  const [running, setRunning] = useState(false);
  const [input, setInput] = useState('');
  const [panelTab, setPanelTab] = useState<'activity' | 'trace' | 'sources'>('activity');
  const [selected, setSelected] = useState<string | null>(null);
  const [policy, setPolicy] = useState<{ open: boolean; target: PolicyTarget | null }>({ open: false, target: null });
  const [historyOpen, setHistoryOpen] = useState(false);
  const bottom = useRef<HTMLDivElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  const status = useQuery({ queryKey: ['ai', 'status'], queryFn: () => api.get<AIStatus>('/v1/ai/status'), staleTime: 300_000 });
  const history = useQuery({ queryKey: ['ai', 'conversations'], queryFn: () => api.get<ConversationSummary[]>('/v1/ai/conversations') });

  // Restore the last conversation (messages, and an approval that is still waiting).
  useEffect(() => {
    if (!conversationId || messages.length) return;
    let cancelled = false;
    api
      .get<Conversation>(`/v1/ai/conversations/${conversationId}`)
      .then((c) => {
        if (cancelled) return;
        setMessages(c.messages);
        setPending(c.pending_action);
      })
      .catch((e) => {
        if (e instanceof ApiError && e.status === 404) {
          setConversationId(null);
          writeConv(null);
        }
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationId]);

  useEffect(() => {
    // Desktop: scroll the conversation pane only. Mobile (pane grows with content): scroll the page.
    const pane = scroller.current;
    if (pane && pane.scrollHeight > pane.clientHeight + 4) pane.scrollTo({ top: pane.scrollHeight, behavior: 'smooth' });
    else if (window.matchMedia('(max-width: 1023px)').matches) bottom.current?.scrollIntoView({ behavior: 'smooth', block: 'end' });
  }, [messages.length, streamText, running]);

  const refreshApp = () => {
    for (const key of ['balances', 'leaves', 'approvals', 'dashboard', 'notifications', 'calendar']) void qc.invalidateQueries({ queryKey: [key] });
  };

  const onEvent = useCallback((ev: StreamEvent) => {
    switch (ev.event) {
      case 'run':
        setConversationId(ev.data.conversation_id);
        writeConv(ev.data.conversation_id);
        break;
      case 'trace':
        setLiveTrace((t) => {
          const i = t.findIndex((x) => x.id === ev.data.id);
          if (i === -1) return [...t, ev.data];
          const next = t.slice();
          next[i] = { ...next[i], ...ev.data };
          return next;
        });
        break;
      case 'token':
        setStreamText((s) => s + ev.data.text);
        break;
      case 'message':
        setStreamText('');
        setMessages((m) => [...m, ev.data]);
        setSelected(ev.data.id);
        if (ev.data.kind === 'action_result') {
          // Also covers a "yes" / "no" typed in the chat instead of a button click.
          const id = ev.data.action?.id;
          if (id) setCardStates((s) => ({ ...s, [id]: ev.data.outcome === 'declined' ? 'declined' : 'approved' }));
          refreshApp();
        }
        break;
      case 'approval':
        setPending(ev.data);
        setCardStates((s) => ({ ...s, [ev.data.id]: 'pending' }));
        break;
      case 'error':
        setMessages((m) => [...m, localMessage('assistant', ev.data.message, { kind: 'error' })]);
        break;
      case 'done':
        if (ev.data.status !== 'awaiting_approval') setPending(null);
        void qc.invalidateQueries({ queryKey: ['ai', 'conversations'] });
        break;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const send = async (raw: string) => {
    const text = raw.trim();
    if (!text || running) return;
    setInput('');
    setMessages((m) => [...m, localMessage('user', text)]);
    setRunning(true);
    setLiveTrace([]);
    setStreamText('');
    setPanelTab('activity');
    const wasPending = pending;
    try {
      await ai.chat(text, conversationId, onEvent);
    } catch (e) {
      toast.error(e);
      setMessages((m) => [...m, localMessage('assistant', e instanceof Error ? e.message : 'Something went wrong', { kind: 'error' })]);
    } finally {
      setRunning(false);
      if (wasPending) setCardStates((s) => (s[wasPending.id] === 'pending' ? { ...s, [wasPending.id]: 'closed' } : s));
      inputRef.current?.focus();
    }
  };

  const decide = async (action: PendingAction, approved: boolean, comment: string | null, leaveType: string | null) => {
    if (!conversationId) return;
    setCardStates((s) => ({ ...s, [action.id]: 'submitting' }));
    setRunning(true);
    setPanelTab('activity');
    try {
      await ai.decide(conversationId, { action_id: action.id, approved, comment, leave_type: leaveType }, onEvent);
      setCardStates((s) => (s[action.id] === 'submitting' ? { ...s, [action.id]: approved ? 'approved' : 'declined' } : s));
    } catch (e) {
      toast.error(e);
      setCardStates((s) => ({ ...s, [action.id]: e instanceof ApiError && e.status === 409 ? 'closed' : 'pending' }));
    } finally {
      setRunning(false);
    }
  };

  const newChat = () => {
    if (running) return;
    setConversationId(null);
    writeConv(null);
    setMessages([]);
    setPending(null);
    setLiveTrace([]);
    setSelected(null);
    setHistoryOpen(false);
    inputRef.current?.focus();
  };

  const openConversation = (id: string) => {
    if (running) return;
    setMessages([]);
    setPending(null);
    setLiveTrace([]);
    setSelected(null);
    setConversationId(id);
    writeConv(id);
    setHistoryOpen(false);
  };

  const deleteConversation = async (id: string) => {
    await api.del(`/v1/ai/conversations/${id}`);
    if (id === conversationId) newChat();
    void qc.invalidateQueries({ queryKey: ['ai', 'conversations'] });
  };

  // The approval card's state for each approval message (live state first, else what happened next).
  const cardState = (m: ChatMessage, i: number): ApprovalState => {
    const id = m.action!.id;
    if (cardStates[id]) return cardStates[id];
    if (pending?.id === id) return 'pending';
    const result = messages.slice(i + 1).find((x) => x.kind === 'action_result' && x.action?.id === id);
    return result ? (result.outcome === 'declined' ? 'declined' : 'approved') : 'closed';
  };

  const selectedMsg = useMemo(() => {
    const assistant = messages.filter((m) => m.role === 'assistant');
    return assistant.find((m) => m.id === selected) ?? assistant[assistant.length - 1];
  }, [messages, selected]);
  const panelTrace = running ? liveTrace : selectedMsg?.trace ?? [];
  const citations: Citation[] = selectedMsg?.citations ?? [];

  const openCitation = (c: Citation) => setPolicy({ open: true, target: { docId: c.doc_id, section: c.section || c.heading } });

  const suggestions = [
    'How many casual leaves do I have?',
    'What are the holidays next month?',
    'Can I carry forward my leave?',
    'I want to take leave next week',
    ...(me.is_manager || me.is_hr ? ['Show pending approvals', 'Who is on leave next week?'] : ['Who is my manager?']),
    ...(me.is_hr ? ['Give me an organization overview'] : []),
  ];

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      void send(input);
    }
  };

  const s = status.data;
  const lastAssistant = [...messages].reverse().find((m) => m.role === 'assistant');

  return (
    <div className="space-y-5">
      <PageHeader
        icon={<Sparkles className="h-5 w-5" />}
        title="AI Assistant"
        subtitle="Your HR assistant: answers from LeaveDesk data and HR policies, and acts only after you confirm"
        actions={
          <>
            {s && (
              <Badge className={s.brain === 'claude' ? 'bg-brand-50 text-brand-700 ring-brand-600/15' : 'bg-slate-100 text-slate-600 ring-slate-500/15'}>
                <span className={clsx('h-1.5 w-1.5 rounded-full', s.brain === 'claude' ? 'bg-brand-500' : 'bg-slate-400')} />
                {s.brain === 'claude' ? `Claude · ${s.model}` : 'Offline mode (rule-based)'}
                {s.tool_transport === 'mcp' && <span className="ml-1 rounded bg-white/70 px-1 text-[9px] font-bold">MCP</span>}
              </Badge>
            )}
            <Button variant="secondary" size="sm" onClick={() => setPolicy({ open: true, target: null })}>
              <BookOpen className="h-4 w-4" /> Policies
            </Button>
            <div className="relative">
              <Button variant="secondary" size="sm" onClick={() => setHistoryOpen((o) => !o)} aria-expanded={historyOpen}>
                <History className="h-4 w-4" /> History
              </Button>
              {historyOpen && (
                <div className="absolute right-0 z-30 mt-2 w-80 overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-pop">
                  <div className="max-h-80 overflow-y-auto py-1">
                    {!history.data?.length && <p className="px-4 py-3 text-sm text-slate-500">No conversations yet.</p>}
                    {history.data?.map((c) => (
                      <div key={c.id} className={clsx('group flex items-center gap-2 px-3 py-2 hover:bg-slate-50', c.id === conversationId && 'bg-brand-50/60')}>
                        <button className="min-w-0 flex-1 text-left" onClick={() => openConversation(c.id)}>
                          <div className="truncate text-sm font-medium text-slate-800">{c.title}</div>
                          <div className="text-[11px] text-slate-500">
                            {fromNow(c.updated_at)}
                            {c.status === 'awaiting_approval' && ' · awaiting your confirmation'}
                          </div>
                        </button>
                        <button className="rounded-lg p-1 text-slate-300 opacity-0 hover:text-rose-500 group-hover:opacity-100" onClick={() => void deleteConversation(c.id)} aria-label="Delete conversation">
                          <Trash2 className="h-3.5 w-3.5" />
                        </button>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
            <Button size="sm" onClick={newChat} disabled={running}>
              <MessageSquarePlus className="h-4 w-4" /> New chat
            </Button>
          </>
        }
      />

      <div className="grid gap-5 lg:h-[calc(100vh-14.5rem)] lg:min-h-[520px] lg:grid-cols-[minmax(0,1fr)_340px]">
        {/* Conversation */}
        <section className="card flex min-h-[480px] min-w-0 flex-col lg:min-h-0">
          <div ref={scroller} className="flex-1 overflow-y-auto px-4 py-5 sm:px-6">
            {!messages.length && !running ? (
              <div className="mx-auto flex h-full max-w-xl flex-col items-center justify-center py-8 text-center">
                <div className="mb-4 flex h-14 w-14 items-center justify-center rounded-2xl bg-gradient-to-br from-brand-500 to-violet-600 text-white shadow-lg shadow-brand-600/25">
                  <Sparkles className="h-7 w-7" />
                </div>
                <h2 className="text-xl font-bold text-slate-900">Hi {me.first_name}, how can I help?</h2>
                <p className="mt-1 text-sm text-slate-500">
                  I check your balance, holidays, team calendar and HR policies in LeaveDesk, and I'll always ask before submitting anything.
                </p>
                <div className="mt-6 grid w-full gap-2 sm:grid-cols-2">
                  {suggestions.slice(0, 6).map((q) => (
                    <button key={q} onClick={() => void send(q)} className="rounded-xl border border-slate-200 bg-white px-3.5 py-2.5 text-left text-sm text-slate-700 shadow-card transition hover:border-brand-300 hover:bg-brand-50/40">
                      {q}
                    </button>
                  ))}
                </div>
              </div>
            ) : (
              <div className="mx-auto max-w-3xl space-y-5">
                {messages.map((m, i) =>
                  m.role === 'user' ? (
                    <div key={m.id} className="flex justify-end gap-2.5">
                      <div className={clsx('max-w-[85%] rounded-2xl rounded-tr-md px-3.5 py-2 text-sm', m.kind === 'decision' ? 'bg-slate-100 italic text-slate-600' : 'bg-brand-600 text-white')}>
                        {m.content}
                      </div>
                      <Avatar person={me} size="sm" />
                    </div>
                  ) : (
                    <div key={m.id} className="flex gap-2.5">
                      <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-brand-500 to-violet-600 text-white">
                        <Sparkles className="h-4 w-4" />
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className={clsx('rounded-2xl rounded-tl-md border px-4 py-3', m.kind === 'error' ? 'border-rose-200 bg-rose-50' : 'border-slate-200/80 bg-white')}>
                          <Markdown text={m.content} onCite={(n) => m.citations?.[n - 1] && openCitation(m.citations[n - 1])} />
                          {m.cards && <AnswerCards cards={m.cards} />}
                          {m.kind === 'approval_request' && m.action && (
                            <ApprovalCard action={m.action} state={cardState(m, i)} onDecide={(ok, c, lt) => void decide(m.action!, ok, c, lt)} />
                          )}
                          {!!m.citations?.length && (
                            <div className="mt-3 flex flex-wrap items-center gap-1.5 border-t border-slate-100 pt-2.5">
                              <span className="text-[11px] font-medium uppercase tracking-wide text-slate-400">Sources</span>
                              {m.citations.map((c, n) => (
                                <button key={c.chunk_id} onClick={() => openCitation(c)} className="inline-flex items-center gap-1 rounded-lg bg-slate-50 px-2 py-1 text-xs text-slate-700 ring-1 ring-inset ring-slate-200 hover:bg-brand-50 hover:text-brand-700 hover:ring-brand-200">
                                  <FileText className="h-3 w-3" />
                                  <span className="font-semibold">[{n + 1}]</span> {c.doc_title} · §{c.section || c.heading}
                                </button>
                              ))}
                            </div>
                          )}
                        </div>
                        <div className="mt-1 flex items-center gap-3 pl-1 text-[11px] text-slate-400">
                          {m.trace?.length ? (
                            <button className="hover:text-brand-600" onClick={() => { setSelected(m.id); setPanelTab('trace'); }}>
                              <ListTree className="mr-0.5 inline h-3 w-3" /> {m.trace.filter((t) => t.node === 'execute_tools').length} tool call(s) · view trace
                            </button>
                          ) : null}
                        </div>
                        {m === lastAssistant && !!m.suggestions?.length && !running && (
                          <div className="mt-2 flex flex-wrap gap-1.5">
                            {m.suggestions.map((q) => (
                              <button key={q} onClick={() => void send(q)} className="rounded-full border border-brand-200 bg-white px-3 py-1 text-xs font-medium text-brand-700 hover:bg-brand-50">
                                {q}
                              </button>
                            ))}
                          </div>
                        )}
                      </div>
                    </div>
                  ),
                )}
                {running && (
                  <div className="flex gap-2.5">
                    <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-brand-500 to-violet-600 text-white">
                      <Sparkles className="h-4 w-4 animate-pulse" />
                    </span>
                    <div className="min-w-0 flex-1 rounded-2xl rounded-tl-md border border-slate-200/80 bg-white px-4 py-3">
                      {streamText ? (
                        <Markdown text={streamText} />
                      ) : (
                        <div className="flex items-center gap-2 text-sm text-slate-500">
                          <span className="flex gap-1">
                            {[0, 1, 2].map((d) => <span key={d} className="h-1.5 w-1.5 animate-bounce rounded-full bg-brand-400" style={{ animationDelay: `${d * 120}ms` }} />)}
                          </span>
                          {[...liveTrace].reverse().find((t) => t.status === 'running')?.label ?? 'Working'}…
                        </div>
                      )}
                    </div>
                  </div>
                )}
                <div ref={bottom} />
              </div>
            )}
          </div>

          <div className="border-t border-slate-100 p-3 sm:p-4">
            <div className="mx-auto flex max-w-3xl items-end gap-2 rounded-2xl border border-slate-200 bg-white p-1.5 shadow-card focus-within:border-brand-400 focus-within:ring-4 focus-within:ring-brand-500/10">
              <textarea
                ref={inputRef}
                rows={1}
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={onKeyDown}
                maxLength={2000}
                placeholder={pending ? 'Reply "yes" to confirm, or ask something else…' : 'Ask about leave, holidays or HR policies…'}
                className="max-h-40 min-h-[40px] flex-1 resize-none border-0 bg-transparent px-2.5 py-2 text-sm placeholder:text-slate-400 focus:outline-none focus:ring-0"
                aria-label="Message the AI assistant"
              />
              <Button className="h-9 w-9 shrink-0 !px-0" onClick={() => void send(input)} disabled={!input.trim() || running} aria-label="Send">
                <ArrowUp className="h-4 w-4" />
              </Button>
            </div>
            <p className="mx-auto mt-1.5 max-w-3xl px-1 text-[11px] text-slate-400">
              Answers come from LeaveDesk and the HR policy library. Nothing is submitted, cancelled or approved without your confirmation.
            </p>
          </div>
        </section>

        {/* Agent panel */}
        <Card
          className="lg:min-h-0"
          bodyClass="flex-1 overflow-y-auto px-5 pb-5 pt-1"
          title={
            <span className="flex items-center gap-2">
              <Activity className="h-4 w-4 text-brand-600" /> Agent
              {running && <span className="h-2 w-2 animate-pulse rounded-full bg-emerald-500" />}
            </span>
          }
          subtitle={running ? 'Working…' : selectedMsg ? 'Last answer' : 'Idle'}
        >
          <Tabs
            value={panelTab}
            onChange={setPanelTab}
            tabs={[
              { value: 'activity', label: 'Activity' },
              { value: 'trace', label: 'Trace' },
              { value: 'sources', label: `Sources${citations.length ? ` (${citations.length})` : ''}` },
            ]}
          />
          {panelTab === 'activity' && <AgentActivity events={panelTrace} running={running} />}
          {panelTab === 'trace' && <AgentTrace events={panelTrace} />}
          {panelTab === 'sources' &&
            (citations.length ? (
              <ul className="space-y-2">
                {citations.map((c, n) => (
                  <li key={c.chunk_id}>
                    <button onClick={() => openCitation(c)} className="w-full rounded-xl border border-slate-200/80 p-3 text-left hover:border-brand-300 hover:bg-brand-50/30">
                      <div className="text-[13px] font-semibold text-slate-800">
                        [{n + 1}] {c.doc_title}
                      </div>
                      <div className="text-[11px] text-slate-500">§{c.section || '—'} {c.heading}</div>
                      <p className="mt-1.5 line-clamp-3 text-xs text-slate-600">{c.snippet}</p>
                    </button>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="px-1 py-4 text-center text-xs text-slate-400">Policy sections cited in an answer appear here.</p>
            ))}
          {s?.fault_injection && (
            <div className="mt-4 rounded-xl bg-amber-50 px-3 py-2 text-[11px] text-amber-800">Fault injection active: {s.fault_injection}</div>
          )}
        </Card>
      </div>

      <PolicyDrawer
        open={policy.open}
        target={policy.target}
        onClose={() => setPolicy({ open: false, target: null })}
        onOpenDoc={(t) => setPolicy({ open: true, target: t })}
      />
    </div>
  );
}
