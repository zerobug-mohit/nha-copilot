import { ThinkingOrb } from "thinking-orbs";

/** Brand teal (tailwind `brand`), so the orb matches the rest of the UI. */
export const ORB_TINT = "#0f7c8b";

/**
 * The co-pilot's avatar. While a turn is live it is a thinking orb (the
 * "composing" variant, drawn at the detailed 64 px preset and scaled to the
 * avatar slot); once the answer is posted
 * it is the solid co-pilot badge (a frozen orb reads as scattered dots).
 */
export default function Avatar({ live = false }: { live?: boolean }) {
  if (live)
    return (
      <div className="flex h-8 w-8 shrink-0 items-center justify-center [&_canvas]:!size-8" aria-hidden>
        <ThinkingOrb state="composing" size={64} theme="light" color={ORB_TINT} />
      </div>
    );
  return (
    <div className="flex h-8 w-8 shrink-0 items-center justify-center" aria-hidden>
      <div className="flex h-7 w-7 items-center justify-center rounded-full bg-gradient-to-br from-brand-mid to-brand-dark text-white shadow-soft animate-in">
        <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor">
          <path d="M12 2l1.9 5.2L19 9l-5.1 1.8L12 16l-1.9-5.2L5 9l5.1-1.8L12 2z" />
          <circle cx="18.5" cy="17.5" r="2" opacity="0.85" />
        </svg>
      </div>
    </div>
  );
}
