"use client";
import { barHeights, dayLabel, type DayStats } from "@/lib/status";

const PLOT_PX = 96;

interface DayBarsProps {
  title: string;
  days: DayStats[];
  value: (day: DayStats) => number | null;
  format: (value: number) => string;
}

/** One series per chart (never two scales on one axis), one bar per day, oldest on the left. */
export function DayBars({ title, days, value, format }: DayBarsProps) {
  const values = days.map(value);
  const heights = barHeights(values, PLOT_PX);
  const readout = (i: number) => {
    const v = values[i];
    return `${dayLabel(days[i].day)}: ${v === null || v === 0 ? "no traffic" : format(v)}`;
  };

  return (
    <figure className="rounded-2xl border border-line bg-surface p-5">
      <figcaption className="text-sm font-semibold">{title}</figcaption>
      <div className="mt-4 flex items-end gap-2 border-b border-line" style={{ height: PLOT_PX + 24 }}>
        {heights.map((h, i) => (
          <div key={days[i].day} className="group relative flex h-full flex-1 flex-col items-center justify-end outline-none"
               tabIndex={0} role="img" aria-label={readout(i)}>
            <span className="pointer-events-none absolute -top-1 z-10 hidden -translate-y-full whitespace-nowrap rounded-md border border-line bg-surface px-2 py-1 text-xs shadow-sm group-hover:block group-focus:block">
              {readout(i)}
            </span>
            <div className="w-full max-w-6 rounded-t bg-accent group-hover:opacity-80 group-focus:opacity-80" style={{ height: h }} />
          </div>
        ))}
      </div>
      <div className="mt-1 flex gap-2 text-[11px] text-muted">
        {days.map((d) => <span key={d.day} className="flex-1 text-center">{dayLabel(d.day)}</span>)}
      </div>
      <details className="mt-3 text-xs text-muted">
        <summary className="cursor-pointer">Show as a table</summary>
        <table className="mt-2 w-full text-left">
          <thead><tr><th className="font-medium">Day</th><th className="font-medium">{title}</th></tr></thead>
          <tbody>
            {days.map((d, i) => (
              <tr key={d.day}><td>{dayLabel(d.day)}</td><td>{values[i] ? format(values[i] as number) : "-"}</td></tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
