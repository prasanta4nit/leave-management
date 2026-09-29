import clsx from 'clsx';
import { CheckCircle2, ShieldCheck, XCircle } from 'lucide-react';
import { useState } from 'react';
import type { PendingAction } from '../../lib/ai';
import { Button } from '../ui';

export type ApprovalState = 'pending' | 'submitting' | 'approved' | 'declined' | 'closed';

/** The human-in-the-loop step: nothing is written to LeaveDesk until the user confirms here (or types "yes"). */
export default function ApprovalCard({ action, state, onDecide }: {
  action: PendingAction;
  state: ApprovalState;
  onDecide: (approved: boolean, comment: string | null, leaveType: string | null) => void;
}) {
  const [comment, setComment] = useState(action.comment ?? '');
  const [leaveType, setLeaveType] = useState<string>(String(action.args.leave_type ?? ''));
  const open = state === 'pending' || state === 'submitting';
  const needComment = action.requires_comment && !comment.trim();
  const tone = action.type === 'decide_request' && action.args.decision === 'reject' ? 'danger' : action.type === 'cancel_leave' ? 'danger' : 'primary';
  const chosen = action.options.find((o) => o.code === leaveType);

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
      </dl>
      {open && (
        <div className="space-y-2.5 border-t border-slate-100 px-4 py-3">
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
        </div>
      )}
      {open && (
        <div className="flex justify-end gap-2 border-t border-slate-100 bg-slate-50/60 px-4 py-2.5">
          <Button variant="secondary" size="sm" disabled={state === 'submitting'} onClick={() => onDecide(false, null, null)}>
            {action.cancel_label}
          </Button>
          <Button
            variant={tone}
            size="sm"
            loading={state === 'submitting'}
            disabled={needComment}
            onClick={() => onDecide(true, comment.trim() || null, action.type === 'create_leave' ? leaveType : null)}
          >
            {action.confirm_label}
          </Button>
        </div>
      )}
    </div>
  );
}
