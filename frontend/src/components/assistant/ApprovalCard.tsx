import clsx from 'clsx';
import { useQuery } from '@tanstack/react-query';
import { CheckCircle2, Info, ShieldCheck, XCircle } from 'lucide-react';
import { useState } from 'react';
import type { PendingAction } from '../../lib/ai';
import { api } from '../../lib/api';
import { useMe } from '../../lib/auth';
import type { EmployeeBrief } from '../../lib/types';
import EmailChips from '../EmailChips';
import { Button } from '../ui';

export type ApprovalState = 'pending' | 'submitting' | 'approved' | 'declined' | 'closed';

export interface Decision {
  approved: boolean;
  comment: string | null;
  leaveType: string | null;
  cc: string[] | null;
}

/** The human-in-the-loop step: nothing is written to LeaveDesk until the user confirms here (or types "yes"). */
export default function ApprovalCard({ action, state, onDecide }: {
  action: PendingAction;
  state: ApprovalState;
  onDecide: (d: Decision) => void;
}) {
  const me = useMe();
  const isLeave = action.type === 'create_leave';
  const [comment, setComment] = useState(action.comment ?? '');
  const [leaveType, setLeaveType] = useState<string>(String(action.args.leave_type ?? ''));
  const [cc, setCc] = useState<string[]>(action.cc ?? []);
  const open = state === 'pending' || state === 'submitting';
  const people = useQuery({ queryKey: ['employees', 'all'], queryFn: () => api.get<EmployeeBrief[]>('/employees'), enabled: isLeave && open });

  const minLength = action.min_comment ?? (action.requires_comment ? 1 : 0);
  const length = comment.trim().length;
  const commentOk = length >= minLength;
  const tone = action.type === 'decide_request' && action.args.decision === 'reject' ? 'danger' : action.type === 'cancel_leave' ? 'danger' : 'primary';
  const chosen = action.options.find((o) => o.code === leaveType);
  const nameOf = (email: string) => action.cc_names?.[email] ?? people.data?.find((p) => p.email.toLowerCase() === email)?.full_name ?? email;

  return (
    <div className={clsx('mt-3 overflow-hidden rounded-2xl border bg-white', open ? 'border-brand-200 shadow-lift' : 'border-slate-200/80')}>
      <div className="flex items-center justify-between gap-2 border-b border-slate-100 bg-slate-50/70 px-4 py-2.5">
        <div className="flex items-center gap-2 text-[13px] font-semibold text-slate-800">
          <ShieldCheck className="h-4 w-4 text-brand-600" /> {action.title}
        </div>
        {state === 'approved' && <span className="flex items-center gap-1 text-xs font-medium text-emerald-600"><CheckCircle2 className="h-3.5 w-3.5" /> Confirmed</span>}
        {state === 'declined' && <span className="flex items-center gap-1 text-xs font-medium text-slate-500"><XCircle className="h-3.5 w-3.5" /> Not submitted</span>}
        {state === 'closed' && <span className="text-xs text-slate-400">No longer pending</span>}
        {open && <span className="text-[11px] font-medium text-amber-600">Needs your confirmation</span>}
      </div>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-2 px-4 py-3 text-[13px]">
        {action.fields.map((f) => (
          <div key={f.label} className="min-w-0">
            <dt className="text-[11px] font-medium uppercase tracking-wide text-slate-400">{f.label}</dt>
            <dd className="truncate font-medium text-slate-800">
              {f.label === 'Leave type' && chosen ? chosen.name : f.label === 'Balance after' && chosen?.balance_after != null ? `${chosen.balance_after} days` : f.value}
            </dd>
          </div>
        ))}
        {isLeave && !open && (
          <>
            <div className="col-span-2 min-w-0">
              <dt className="text-[11px] font-medium uppercase tracking-wide text-slate-400">Reason</dt>
              <dd className="text-slate-700">{comment}</dd>
            </div>
            {cc.length > 0 && (
              <div className="col-span-2 min-w-0">
                <dt className="text-[11px] font-medium uppercase tracking-wide text-slate-400">CC</dt>
                <dd className="truncate text-slate-700">{cc.map(nameOf).join(', ')}</dd>
              </div>
            )}
          </>
        )}
      </dl>
      {open && (
        <div className="space-y-3 border-t border-slate-100 px-4 py-3">
          {action.options.length > 1 && (
            <label className="block">
              <span className="label">Leave type</span>
              <select className="input" value={leaveType} onChange={(e) => setLeaveType(e.target.value)} disabled={state === 'submitting'}>
                {action.options.map((o) => (
                  <option key={o.code} value={o.code}>
                    {o.name} — {o.total_days} day(s){o.balance_after != null ? `, ${o.balance_after} left after` : ''}
                  </option>
                ))}
              </select>
            </label>
          )}
          {isLeave ? (
            <>
              <div>
                <label htmlFor={`reason-${action.id}`} className="label">
                  Reason <span className="text-rose-500">*</span>
                </label>
                <textarea
                  id={`reason-${action.id}`}
                  className="input min-h-[72px]"
                  value={comment}
                  maxLength={1000}
                  onChange={(e) => setComment(e.target.value)}
                  placeholder="Tell your approver why you need this time off"
                  disabled={state === 'submitting'}
                  aria-describedby={`reason-count-${action.id}`}
                />
                <p id={`reason-count-${action.id}`} className={clsx('mt-1 text-xs', commentOk ? 'text-emerald-600' : 'text-slate-500')}>
                  {commentOk ? `✓ ${length} characters` : `${length} / ${minLength} characters minimum`}
                </p>
              </div>
              <div>
                <label htmlFor={`cc-${action.id}`} className="label">
                  CC <span className="font-normal text-slate-400">(optional)</span>
                </label>
                <EmailChips
                  id={`cc-${action.id}`}
                  value={cc}
                  onChange={setCc}
                  people={people.data ?? []}
                  exclude={[me.email]}
                  max={action.max_cc ?? 10}
                  placeholder="Add colleagues by name or email"
                />
                {!!action.cc_notes?.length && (
                  <ul className="mt-1.5 space-y-0.5">
                    {action.cc_notes.map((n) => (
                      <li key={n} className="flex items-start gap-1.5 text-xs text-amber-700">
                        <Info className="mt-0.5 h-3 w-3 shrink-0" /> {n}
                      </li>
                    ))}
                  </ul>
                )}
                <p className="mt-1 text-xs text-slate-500">They're copied on this request, the decision and any cancellation.</p>
              </div>
            </>
          ) : (
            <label className="block">
              <span className="label">{action.comment_label}</span>
              <input
                className="input"
                value={comment}
                maxLength={500}
                onChange={(e) => setComment(e.target.value)}
                placeholder={action.requires_comment ? 'Required' : 'Optional'}
                disabled={state === 'submitting'}
              />
            </label>
          )}
        </div>
      )}
      {open && (
        <div className="flex justify-end gap-2 border-t border-slate-100 bg-slate-50/60 px-4 py-2.5">
          <Button variant="secondary" size="sm" disabled={state === 'submitting'} onClick={() => onDecide({ approved: false, comment: null, leaveType: null, cc: null })}>
            {action.cancel_label}
          </Button>
          <Button
            variant={tone}
            size="sm"
            loading={state === 'submitting'}
            disabled={!commentOk}
            onClick={() => onDecide({ approved: true, comment: comment.trim() || null, leaveType: isLeave ? leaveType : null, cc: isLeave ? cc : null })}
          >
            {action.confirm_label}
          </Button>
        </div>
      )}
    </div>
  );
}
