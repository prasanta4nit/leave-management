import clsx from 'clsx';
import { AlertTriangle, CalendarHeart, CheckCircle2, Users, XCircle } from 'lucide-react';
import { fmtDate } from '../../lib/format';
import type { AnswerCard, BalancesCard, EligibilityCard, HolidaysCard, RequestsCard } from '../../lib/ai';
import { Badge, StatusBadge } from '../ui';

export default function AnswerCards({ cards }: { cards: AnswerCard[] }) {
  if (!cards.length) return null;
  return (
    <div className="mt-3 space-y-3">
      {cards.map((c, i) => {
        switch (c.type) {
          case 'eligibility':
            return <Eligibility key={i} card={c} />;
          case 'balances':
            return <Balances key={i} card={c} />;
          case 'holidays':
            return <Holidays key={i} card={c} />;
          case 'requests':
            return <Requests key={i} card={c} />;
          default:
            return null;
        }
      })}
    </div>
  );
}

const shortDate = (d: string) => fmtDate(d, 'EEE dd MMM');

function Stat({ label, value, tone }: { label: string; value: string | number; tone?: 'brand' | 'muted' }) {
  return (
    <div className={clsx('rounded-xl px-3 py-2', tone === 'brand' ? 'bg-brand-50' : 'bg-slate-50')}>
      <div className="text-[11px] font-medium uppercase tracking-wide text-slate-500">{label}</div>
      <div className={clsx('font-display text-lg font-bold', tone === 'brand' ? 'text-brand-700' : 'text-slate-900')}>{value}</div>
    </div>
  );
}

function Eligibility({ card }: { card: EligibilityCard }) {
  const verdict = {
    eligible: { text: 'Eligible', cls: 'bg-emerald-50 text-emerald-700 ring-emerald-600/15', icon: <CheckCircle2 className="h-3.5 w-3.5" /> },
    not_eligible: { text: 'Not eligible', cls: 'bg-rose-50 text-rose-700 ring-rose-600/15', icon: <XCircle className="h-3.5 w-3.5" /> },
    holiday_only: { text: 'No leave needed', cls: 'bg-sky-50 text-sky-700 ring-sky-600/15', icon: <CalendarHeart className="h-3.5 w-3.5" /> },
    unverified: { text: 'Not verified', cls: 'bg-amber-50 text-amber-700 ring-amber-600/15', icon: <AlertTriangle className="h-3.5 w-3.5" /> },
  }[card.status];
  return (
    <div className="rounded-2xl border border-slate-200/80 bg-white p-4">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <div className="text-[13px] font-semibold text-slate-900">{card.range}</div>
          {card.leave_type && <div className="text-xs text-slate-500">{card.leave_type.name}</div>}
        </div>
        <Badge className={verdict.cls}>
          {verdict.icon}
          {verdict.text}
        </Badge>
      </div>
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="Requested" value={`${card.calendar_days}d`} />
        <Stat label="Weekend" value={card.weekends ?? '—'} />
        <Stat label="Holidays" value={card.holidays?.length ?? 0} />
        <Stat label="Working days" value={card.working_days ?? '—'} tone="brand" />
      </div>
      {card.available != null && card.balance_after != null && (
        <div className="mt-3">
          <div className="mb-1 flex justify-between text-xs text-slate-500">
            <span>Balance</span>
            <span>
              {card.available} → <span className="font-semibold text-slate-800">{card.balance_after}</span> days
            </span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-slate-100">
            <div className="h-full rounded-full bg-brand-500" style={{ width: `${card.available > 0 ? Math.max(0, (card.balance_after / card.available) * 100) : 0}%` }} />
          </div>
        </div>
      )}
      {!!card.holidays?.length && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {card.holidays.map((h) => (
            <Badge key={h.date} className="bg-sky-50 text-sky-700 ring-sky-600/15">
              <CalendarHeart className="h-3 w-3" /> {shortDate(h.date)} · {h.name}
            </Badge>
          ))}
        </div>
      )}
      {card.team_checked && (
        <div className="mt-3 flex items-start gap-2 text-xs text-slate-600">
          <Users className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-400" />
          {card.conflicts?.length ? (
            <span>
              Also away:{' '}
              {card.conflicts.map((c, i) => (
                <span key={i}>
                  {i > 0 && ', '}
                  <span className="font-medium text-slate-800">{c.employee}</span> ({c.leave_type}
                  {c.status === 'PENDING' ? ', pending' : ''})
                </span>
              ))}
            </span>
          ) : (
            <span>No teammates away</span>
          )}
        </div>
      )}
      {card.candidates && card.candidates.length > 1 && (
        <div className="mt-3 divide-y divide-slate-100 rounded-xl border border-slate-100">
          {card.candidates.map((c) => (
            <div key={c.leave_type.code} className="flex items-center justify-between gap-3 px-3 py-1.5 text-xs">
              <span className="flex items-center gap-1.5 font-medium text-slate-700">
                {c.eligible ? <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" /> : <XCircle className="h-3.5 w-3.5 text-rose-400" />}
                {c.leave_type.name}
              </span>
              <span className="truncate text-right text-slate-500">
                {c.eligible ? `${c.total_days} day(s) · ${c.balance_after ?? '∞'} left after` : c.reason}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function Balances({ card }: { card: BalancesCard }) {
  return (
    <div className="grid gap-2 sm:grid-cols-2">
      {card.rows.map((r) => (
        <div key={r.leave_type_code} className="flex items-center gap-3 rounded-2xl border border-slate-200/80 bg-white px-3.5 py-2.5">
          <span className="h-8 w-1.5 shrink-0 rounded-full" style={{ backgroundColor: r.color }} />
          <div className="min-w-0 flex-1">
            <div className="truncate text-[13px] font-medium text-slate-800">{r.leave_type_name}</div>
            <div className="text-[11px] text-slate-500">
              {r.is_unlimited ? 'No fixed quota' : `${r.credited} credited · ${r.used} used${r.pending ? ` · ${r.pending} pending` : ''}`}
            </div>
          </div>
          <div className="text-right font-display text-xl font-bold text-slate-900">{r.is_unlimited ? '∞' : r.available}</div>
        </div>
      ))}
    </div>
  );
}

function Holidays({ card }: { card: HolidaysCard }) {
  if (!card.rows.length) return null;
  return (
    <div className="divide-y divide-slate-100 rounded-2xl border border-slate-200/80 bg-white">
      {card.rows.map((h) => (
        <div key={h.date + h.name} className="flex items-center gap-3 px-3.5 py-2">
          <div className="w-12 shrink-0 rounded-lg bg-slate-50 py-1 text-center">
            <div className="text-[10px] font-semibold uppercase text-slate-400">{fmtDate(h.date, 'MMM')}</div>
            <div className="font-display text-base font-bold leading-none text-slate-800">{fmtDate(h.date, 'dd')}</div>
          </div>
          <div className="min-w-0 flex-1">
            <div className="truncate text-[13px] font-medium text-slate-800">{h.name}</div>
            <div className="text-[11px] text-slate-500">{h.weekday}</div>
          </div>
          {h.is_optional && <Badge className="bg-violet-50 text-violet-700 ring-violet-600/15">{h.opted_in ? 'Opted in' : 'Optional'}</Badge>}
        </div>
      ))}
    </div>
  );
}

function Requests({ card }: { card: RequestsCard }) {
  if (!card.rows.length) return null;
  return (
    <div className="divide-y divide-slate-100 rounded-2xl border border-slate-200/80 bg-white">
      {card.rows.map((r) => (
        <div key={`${r.kind}${r.id}`} className="flex items-center gap-3 px-3.5 py-2 text-[13px]">
          <span className="h-2 w-2 shrink-0 rounded-full" style={{ backgroundColor: r.color ?? '#94a3b8' }} />
          <div className="min-w-0 flex-1">
            <div className="truncate font-medium text-slate-800">
              #{r.id} {card.title !== 'history' && `${r.employee} · `}
              {r.leave_type}
            </div>
            <div className="text-[11px] text-slate-500">
              {r.start_date === r.end_date ? shortDate(r.start_date) : `${shortDate(r.start_date)} – ${shortDate(r.end_date)}`} · {r.total_days} day(s)
            </div>
          </div>
          <StatusBadge status={r.status} />
        </div>
      ))}
    </div>
  );
}
