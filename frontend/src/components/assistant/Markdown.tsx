import { Fragment, type ReactNode } from 'react';

/**
 * The small markdown subset the assistant writes: paragraphs, "- " bullet lists, **bold** and
 * [n] citation markers. Built as React nodes, never as HTML.
 */
export default function Markdown({ text, onCite, className }: { text: string; onCite?: (n: number) => void; className?: string }) {
  const blocks = text.trim().split(/\n{2,}/);
  return (
    <div className={className ?? 'space-y-2.5 text-sm leading-relaxed text-slate-700'}>
      {blocks.map((block, i) => {
        const lines = block.split('\n');
        if (lines.every((l) => /^\s*[-*•] /.test(l))) {
          return (
            <ul key={i} className="space-y-1">
              {lines.map((l, j) => (
                <li key={j} className="flex gap-2">
                  <span className="mt-[9px] h-1 w-1 shrink-0 rounded-full bg-slate-400" />
                  <span>{inline(l.replace(/^\s*[-*•] /, ''), onCite)}</span>
                </li>
              ))}
            </ul>
          );
        }
        return (
          <p key={i}>
            {lines.map((l, j) => (
              <Fragment key={j}>
                {j > 0 && <br />}
                {inline(l, onCite)}
              </Fragment>
            ))}
          </p>
        );
      })}
    </div>
  );
}

function inline(text: string, onCite?: (n: number) => void): ReactNode[] {
  return text.split(/(\*\*[^*]+\*\*|\[\d+\])/g).map((part, i) => {
    if (/^\*\*[^*]+\*\*$/.test(part)) return <strong key={i} className="font-semibold text-slate-900">{part.slice(2, -2)}</strong>;
    const cite = /^\[(\d+)\]$/.exec(part);
    if (cite) {
      const n = Number(cite[1]);
      return (
        <button
          key={i}
          type="button"
          onClick={() => onCite?.(n)}
          className="mx-0.5 inline-flex h-4 min-w-4 -translate-y-1 items-center justify-center rounded bg-brand-50 px-1 text-[10px] font-semibold text-brand-700 ring-1 ring-inset ring-brand-600/20 hover:bg-brand-100"
          title="Open source"
        >
          {n}
        </button>
      );
    }
    return <Fragment key={i}>{part}</Fragment>;
  });
}
