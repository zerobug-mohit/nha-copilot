import { ThinkingOrb } from "thinking-orbs";
import copilotMark from "../assets/logos/copilot-mark.svg";

/** ABDM navy (tailwind `brand`), so the orb matches the rest of the UI. */
export const ORB_TINT = "#264488";

/**
 * The co-pilot's avatar: the thinking orb ("composing", drawn at the detailed
 * 64 px preset and scaled to the 32 px slot). It moves while a turn is live; at
 * rest it is the Co-Pilot's identity mark, the same orb held on one frame and
 * drawn as a vector (scripts/make-orb-mark.mjs). Same slot: nothing shifts.
 */
export default function Avatar({ live = false }: { live?: boolean }) {
  return (
    <div className="flex h-8 w-8 shrink-0 items-center justify-center [&_canvas]:!size-8" aria-hidden>
      {live ? (
        <ThinkingOrb state="composing" size={64} theme="light" color={ORB_TINT} />
      ) : (
        <img src={copilotMark} alt="" className="h-8 w-8" draggable={false} />
      )}
    </div>
  );
}
