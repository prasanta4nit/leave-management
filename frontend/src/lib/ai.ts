import { ApiError, authHeaders } from './api';
import { config } from './config';

export type TraceStatus = 'running' | 'ok' | 'error' | 'warning' | 'waiting' | 'skipped' | 'retry' | 'fallback';

export interface TraceEvent {
  id: string;
  node: string;
  label: string;
  tool: string | null;
  status: TraceStatus;
  summary: string;
  duration_ms?: number;
  transport?: 'mcp' | 'direct' | 'none';
  attempts?: number;
  fallback?: boolean;
  notes?: string[];
  ts: string;
}

export interface Citation {
  doc_id: string;
  doc_title: string;
  section: string;
  heading: string;
  path: string;
  snippet: string;
  score: number;
  chunk_id: string;
}

export interface ActionField {
  label: string;
  value: string;
}

export interface PendingAction {
  id: string;
  type: 'create_leave' | 'cancel_leave' | 'decide_request';
  tool: string;
  title: string;
  args: Record<string, unknown>;
  fields: ActionField[];
  options: { code: string; name: string; total_days: number; balance_after: number | null }[];
  confirm_label: string;
  cancel_label: string;
  requires_comment: boolean;
  comment_label: string;
  comment: string;
  min_comment?: number; // leave reason: LeaveDesk's minimum length
  cc?: string[]; // leave: addresses to copy, editable on the card
  cc_names?: Record<string, string>;
  cc_notes?: string[];
  max_cc?: number;
  status?: string;
}

export interface EligibilityCard {
  type: 'eligibility';
  status: 'eligible' | 'not_eligible' | 'holiday_only' | 'unverified';
  range: string;
  calendar_days: number;
  working_days?: number;
  weekends?: number;
  holidays?: { date: string; name: string }[];
  available?: number | null;
  balance_after?: number | null;
  leave_type?: { code: string; name: string };
  reason?: string | null;
  conflicts?: { employee: string; leave_type: string; start_date: string; end_date: string; status: string }[];
  team_checked?: boolean;
  candidates?: { leave_type: { code: string; name: string }; eligible: boolean; reason: string | null; total_days: number | null; balance_after: number | null }[];
}

export interface BalancesCard {
  type: 'balances';
  year: number;
  rows: { leave_type_name: string; leave_type_code: string; color: string; is_unlimited: boolean; credited: number; used: number; pending: number; available: number | null }[];
}

export interface HolidaysCard {
  type: 'holidays';
  calendar: string | null;
  rows: { date: string; weekday: string; name: string; is_optional: boolean; opted_in?: boolean }[];
}

export interface RequestsCard {
  type: 'requests';
  title: string;
  rows: { id: number; kind: string; employee: string; leave_type: string; color: string | null; start_date: string; end_date: string; total_days: number; status: string }[];
}

export type AnswerCard = EligibilityCard | BalancesCard | HolidaysCard | RequestsCard;

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  kind?: 'answer' | 'clarification' | 'approval_request' | 'action_result' | 'error' | 'decision';
  ts: string;
  run_id?: string;
  cards?: AnswerCard[];
  citations?: Citation[];
  suggestions?: string[];
  action?: PendingAction | null;
  outcome?: 'done' | 'declined' | 'failed' | null;
  trace?: TraceEvent[];
}

export interface Conversation {
  id: string;
  messages: ChatMessage[];
  pending_action: PendingAction | null;
  status: string;
}

export interface ConversationSummary {
  id: string;
  title: string;
  status: string;
  updated_at: string;
}

export interface AIStatus {
  brain: 'claude' | 'rules';
  model: string | null;
  tool_transport: string;
  mcp: string;
  store: string;
  vector_store: string;
  embeddings: string;
  policy_documents: number;
  fault_injection: string | null;
  role: string;
}

export interface PolicySummary {
  id: string;
  title: string;
  version: string;
  effective: string;
  countries: string[];
  leave_types: string[];
  source: 'builtin' | 'uploaded';
  applies_to_me: boolean;
}

export interface PolicyDocument extends PolicySummary {
  preamble: string;
  sections: { level: number; number: string; heading: string; title: string; anchor: string; markdown: string; countries: string[] }[];
}

export type StreamEvent =
  | { event: 'run'; data: { run_id: string; conversation_id: string; brain: string } }
  | { event: 'trace'; data: TraceEvent }
  | { event: 'token'; data: { text: string } }
  | { event: 'message'; data: ChatMessage }
  | { event: 'approval'; data: PendingAction }
  | { event: 'error'; data: { message: string } }
  | { event: 'done'; data: { status: string; conversation_id: string; run_id: string } };

/** POST to an AI endpoint and consume its server-sent events (EventSource cannot POST or send auth headers). */
async function stream(path: string, body: unknown, onEvent: (e: StreamEvent) => void, signal?: AbortSignal): Promise<void> {
  const res = await fetch(`${config.apiBaseUrl}${path}`, {
    method: 'POST',
    headers: { ...(await authHeaders()), 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(body),
    signal,
  });
  if (!res.ok || !res.body) {
    let detail = `Request failed (${res.status})`;
    try {
      const j = await res.json();
      if (typeof j?.detail === 'string') detail = j.detail;
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, detail);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let idx: number;
    while ((idx = buffer.indexOf('\n\n')) !== -1) {
      const chunk = buffer.slice(0, idx);
      buffer = buffer.slice(idx + 2);
      let event = 'message';
      const data: string[] = [];
      for (const line of chunk.split('\n')) {
        if (line.startsWith('event:')) event = line.slice(6).trim();
        else if (line.startsWith('data:')) data.push(line.slice(5).trimStart());
      }
      if (data.length) onEvent({ event, data: JSON.parse(data.join('\n')) } as StreamEvent);
    }
  }
}

export const ai = {
  chat: (message: string, conversationId: string | null, onEvent: (e: StreamEvent) => void, signal?: AbortSignal) =>
    stream('/v1/ai/chat', { message, conversation_id: conversationId }, onEvent, signal),
  decide: (
    conversationId: string,
    body: { action_id: string; approved: boolean; comment?: string | null; leave_type?: string | null; cc_emails?: string[] | null },
    onEvent: (e: StreamEvent) => void,
  ) => stream(`/v1/ai/chat/${conversationId}/approval`, body, onEvent),
};
