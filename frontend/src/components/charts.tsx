// Single-hue bar lists. One series per chart, so no legend: the card title names what is plotted.
// Bars are 10px thick with a 4px rounded data end, grow from one baseline, carry their value at
// the tip in text ink, and give name, count and share on hover and to screen readers. Labels wrap
// rather than clip, and on narrow screens each bar drops under its label.

import { formatCount, formatPercent } from "../lib/format";

export interface BarDatum {
  key: string;
  label: string;
  value: number;
}

/** Ranked or naturally ordered bars, scaled to the largest value. */
export function BarList({ data, total, empty = "Nothing yet." }: { data: BarDatum[]; total?: number; empty?: string }) {
  const rows = data.filter((d) => d.value > 0);
  if (!rows.length) return <p className="py-2 text-sm text-slate-500">{empty}</p>;
  const max = Math.max(...rows.map((d) => d.value));
  const whole = total ?? rows.reduce((sum, d) => sum + d.value, 0);
  return (
    <ul className="space-y-2.5">
      {rows.map((d) => {
        const share = whole ? d.value / whole : 0;
        const description = `${d.label}: ${formatCount(d.value)} (${formatPercent(share)})`;
        return (
          <li
            key={d.key}
            className="group grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1 text-sm sm:grid-cols-[minmax(8rem,14rem)_1fr_auto]"
            title={description}
          >
            <span className="leading-snug text-slate-700">{d.label}</span>
            <span
              className="relative order-last col-span-2 flex h-3 items-center sm:order-none sm:col-span-1 sm:h-6"
              role="img"
              aria-label={description}
            >
              <span
                className="h-2.5 rounded-r bg-brand-600 transition-opacity group-hover:opacity-80"
                style={{ width: `${Math.max((d.value / max) * 100, 1.5)}%` }}
              />
            </span>
            <span className="min-w-10 text-right font-medium text-slate-900 tabular-nums">{formatCount(d.value)}</span>
          </li>
        );
      })}
    </ul>
  );
}

export interface MeterDatum {
  key: string;
  label: string;
  value: number;
  /** The whole this row is a share of. */
  of: number;
  hint?: string;
}

/** One ratio per row against its own whole, e.g. a funnel from contacts to visits. */
export function MeterList({ data }: { data: MeterDatum[] }) {
  return (
    <ul className="space-y-3">
      {data.map((d) => {
        const ratio = d.of ? Math.min(d.value / d.of, 1) : 0;
        const description = `${d.label}: ${formatCount(d.value)} of ${formatCount(d.of)} (${formatPercent(ratio)})`;
        return (
          <li key={d.key} title={description}>
            <div className="mb-1 flex items-baseline justify-between gap-3 text-sm">
              <span className="text-slate-700">
                {d.label}
                {d.hint && <span className="ml-1.5 text-xs text-slate-500">{d.hint}</span>}
              </span>
              <span className="tabular-nums">
                <span className="font-medium text-slate-900">{formatCount(d.value)}</span>
                <span className="ml-1.5 text-xs text-slate-500">{d.of ? formatPercent(ratio) : "—"}</span>
              </span>
            </div>
            <div className="h-2.5 rounded bg-brand-100" role="img" aria-label={description}>
              {ratio > 0 && (
                <div className="h-full rounded bg-brand-600" style={{ width: `${Math.max(ratio * 100, 1)}%` }} />
              )}
            </div>
          </li>
        );
      })}
    </ul>
  );
}
