import {
  ArrowRight,
  BarChart3,
  BellRing,
  BookOpen,
  Bot,
  CalendarCheck,
  FlaskConical,
  Info,
  LayoutGrid,
  ListChecks,
  ShieldCheck,
  Sparkles,
  UserCog,
  Users,
  Workflow,
} from 'lucide-react';
import type { ReactNode } from 'react';
import { useNavigate } from 'react-router-dom';
import { Badge, Button, Card, IconBubble, PageHeader } from '../components/ui';

const APP_VERSION = '1.0';

const CAPABILITIES: { label: string; icon: ReactNode }[] = [
  { label: 'Employee Directory & Profiles', icon: <Users className="h-5 w-5" /> },
  { label: 'Leave & Holiday Management', icon: <CalendarCheck className="h-5 w-5" /> },
  { label: 'Employee Self-Service', icon: <UserCog className="h-5 w-5" /> },
  { label: 'HR Policies & Information', icon: <BookOpen className="h-5 w-5" /> },
  { label: 'Notifications & Approval Workflows', icon: <BellRing className="h-5 w-5" /> },
  { label: 'Employee & Team Insights', icon: <BarChart3 className="h-5 w-5" /> },
];

// How the current assistant works, stated plainly so it isn't mistaken for generative AI.
const ASSISTANT_FACTS: { title: string; text: string; icon: ReactNode }[] = [
  { title: 'Predefined rules', text: 'Responses follow rules and workflows defined in advance.', icon: <Workflow className="h-4 w-4" /> },
  { title: 'Predefined information', text: 'Answers come from configured employee and HR information.', icon: <ListChecks className="h-4 w-4" /> },
  { title: 'No generative AI', text: 'Does not use generative AI or autonomous AI agents.', icon: <ShieldCheck className="h-4 w-4" /> },
];

export default function About() {
  const navigate = useNavigate();
  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <PageHeader icon={<Info className="h-5 w-5" />} title="About Employee Desk" subtitle="Employee & Performance Management Platform" />

      <section className="card flex flex-col gap-4 p-6 sm:flex-row sm:items-center sm:gap-5">
        <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-2xl bg-gradient-to-br from-brand-500 to-violet-600 font-display text-2xl font-extrabold text-white shadow-sm shadow-brand-600/30">
          E
        </div>
        <p className="text-[15px] leading-relaxed text-slate-600">
          Employee Desk is an internal platform designed to simplify and streamline everyday employee and HR-related processes, including employee
          information, leave management, performance feedback, and employee self-service.
        </p>
      </section>

      <Card title="Key capabilities" subtitle="What Employee Desk brings together in one place" icon={<LayoutGrid className="h-4 w-4" />}>
        <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {CAPABILITIES.map((c) => (
            <li key={c.label} className="flex items-center gap-3 rounded-xl border border-slate-200/70 bg-slate-50/50 p-3.5">
              <IconBubble>{c.icon}</IconBubble>
              <span className="text-sm font-medium leading-snug text-slate-800">{c.label}</span>
            </li>
          ))}
        </ul>
      </Card>

      <Card
        title="AI Assistant"
        icon={<Bot className="h-4 w-4" />}
        action={
          <Badge className="bg-slate-100 text-slate-700 ring-slate-500/15">
            <span className="h-1.5 w-1.5 rounded-full bg-slate-500" />
            Rule-Based AI · Current Version
          </Badge>
        }
      >
        <p className="text-sm leading-relaxed text-slate-600">
          Employee Desk currently includes a <strong className="font-semibold text-slate-800">rule-based AI Assistant</strong> designed to help users
          navigate the application and access predefined employee and HR information. The assistant currently operates using predefined rules and
          workflows and does not use generative AI or autonomous AI agents.
        </p>
        <div className="mt-4 grid gap-3 md:grid-cols-3">
          {ASSISTANT_FACTS.map((f) => (
            <div key={f.title} className="flex items-start gap-2.5 rounded-xl bg-slate-50 px-3.5 py-3 ring-1 ring-inset ring-slate-200/70">
              <span className="mt-0.5 text-slate-500">{f.icon}</span>
              <div className="min-w-0">
                <div className="text-sm font-medium text-slate-800">{f.title}</div>
                <div className="text-xs leading-relaxed text-slate-500">{f.text}</div>
              </div>
            </div>
          ))}
        </div>
        <div className="mt-4 flex items-start gap-3 rounded-xl border border-dashed border-slate-300 px-4 py-3">
          <Sparkles className="mt-0.5 h-4 w-4 shrink-0 text-brand-500" />
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium text-slate-800">Generative AI</span>
              <Badge className="bg-brand-50 text-brand-700 ring-brand-600/15">Future · Planned</Badge>
            </div>
            <p className="mt-0.5 text-xs leading-relaxed text-slate-500">
              Generative AI capabilities are planned for a later release, subject to evaluation and approval. They are not part of the current version.
            </p>
          </div>
        </div>
        <div className="mt-4">
          <Button variant="soft" size="sm" onClick={() => navigate('/assistant')}>
            Open AI Assistant <ArrowRight className="h-3.5 w-3.5" />
          </Button>
        </div>
      </Card>

      <div role="note" className="flex items-start gap-3 rounded-2xl border border-amber-200/80 bg-amber-50/70 px-5 py-4">
        <FlaskConical className="mt-0.5 h-5 w-5 shrink-0 text-amber-600" />
        <p className="text-sm leading-relaxed text-amber-900">
          <span className="font-semibold">Trial Application:</span> This application is currently being evaluated as a trial solution. Final features,
          information, workflows, and decisions are subject to change based on HR and management requirements and approval.
        </p>
      </div>

      <div className="card flex items-start gap-3 px-5 py-4">
        <ShieldCheck className="mt-0.5 h-5 w-5 shrink-0 text-slate-500" />
        <div>
          <div className="text-sm font-semibold text-slate-900">Internal Use Only</div>
          <p className="mt-0.5 text-sm leading-relaxed text-slate-600">
            Employee Desk is intended for authorized internal users. Information available through the application may contain confidential employee
            and organizational information.
          </p>
        </div>
      </div>

      <footer className="flex flex-col gap-2 border-t border-slate-200 pt-5 text-xs text-slate-500 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <span className="font-medium text-slate-700">Developed &amp; Maintained by:</span> Gateway Engineering Team
        </div>
        <div className="flex items-center gap-3">
          <span>
            <span className="font-medium text-slate-700">Version:</span> {APP_VERSION}
          </span>
          <span className="h-3 w-px bg-slate-300" />
          <span>© 2026 Internal Use</span>
        </div>
      </footer>
    </div>
  );
}
