import { setUnits, useUnits } from "../lib/units";

/** Number style for the whole interface: lakh/crore (default) or million. */
export default function UnitsToggle() {
  const units = useUnits();
  const opt = (u: "indian" | "international", label: string, title: string) => (
    <button
      type="button"
      onClick={() => setUnits(u)}
      aria-pressed={units === u}
      title={title}
      className={`px-2 py-0.5 transition ${
        units === u ? "bg-brand text-white" : "text-ink-muted hover:text-ink"
      }`}
    >
      {label}
    </button>
  );
  return (
    <div
      className="hidden overflow-hidden rounded-full border border-line text-[11px] font-medium sm:flex"
      role="group"
      aria-label="Number style"
    >
      {opt("indian", "Lakh · Cr", "Indian style: 45,91,910 · 45.9L · 1.5Cr")}
      {opt("international", "Million", "International style: 4,591,910 · 4.6M")}
    </div>
  );
}
