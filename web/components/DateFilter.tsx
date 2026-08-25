"use client";

// Compact Day / Month / Year filter shared by the Tasks and History drawers. "all" disables a
// dimension; `matchStamp` applies the filter to an epoch-seconds timestamp client-side.
export type DateFilterValue = { year: number | "all"; month: number | "all"; day: number | "all" };

export const DATE_FILTER_ALL: DateFilterValue = { year: "all", month: "all", day: "all" };

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function matchStamp(tsSecs: number | null | undefined, f: DateFilterValue): boolean {
  if (f.year === "all" && f.month === "all" && f.day === "all") return true;
  if (!tsSecs) return false;
  const d = new Date(tsSecs * 1000);
  if (f.year !== "all" && d.getFullYear() !== f.year) return false;
  if (f.month !== "all" && d.getMonth() !== f.month) return false;
  if (f.day !== "all" && d.getDate() !== f.day) return false;
  return true;
}

export function DateFilter({
  value,
  onChange,
  years,
}: {
  value: DateFilterValue;
  onChange: (v: DateFilterValue) => void;
  years: number[]; // years present in the data, newest first
}) {
  const sel =
    "rounded-lg border border-border bg-bg-elevated px-1.5 py-1 text-[11.5px] text-text-muted focus:outline-none";
  const num = (s: string): number | "all" => (s === "all" ? "all" : Number(s));
  const active = value.year !== "all" || value.month !== "all" || value.day !== "all";
  return (
    <div className="flex items-center gap-1.5">
      <select aria-label="Filter by day" className={sel} value={String(value.day)} onChange={(e) => onChange({ ...value, day: num(e.target.value) })}>
        <option value="all">Day</option>
        {Array.from({ length: 31 }, (_, i) => i + 1).map((d) => (
          <option key={d} value={d}>{d}</option>
        ))}
      </select>
      <select aria-label="Filter by month" className={sel} value={String(value.month)} onChange={(e) => onChange({ ...value, month: num(e.target.value) })}>
        <option value="all">Month</option>
        {MONTHS.map((m, i) => (
          <option key={m} value={i}>{m}</option>
        ))}
      </select>
      <select aria-label="Filter by year" className={sel} value={String(value.year)} onChange={(e) => onChange({ ...value, year: num(e.target.value) })}>
        <option value="all">Year</option>
        {years.map((y) => (
          <option key={y} value={y}>{y}</option>
        ))}
      </select>
      {active && (
        <button
          onClick={() => onChange(DATE_FILTER_ALL)}
          className="rounded px-1 text-[11px] text-text-faint hover:text-text"
          title="Clear date filter"
          aria-label="Clear date filter"
        >
          ✕
        </button>
      )}
    </div>
  );
}
