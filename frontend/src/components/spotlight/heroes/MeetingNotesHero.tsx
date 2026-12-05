import { motion, useReducedMotion } from "framer-motion";

/* Meeting notes hero: the Meetings tab's two-people mark, enlarged,
   each person in their speaker tint (--spk-1, --spk-2). Short sound arcs
   beside each head take turns, so the two read as a conversation. Static
   under reduced motion. Fills come from theme tokens. */

const PEOPLE = [
  { cx: 57, tint: "var(--spk-1)", arcX: 41, flip: -1, delay: 0 },
  { cx: 103, tint: "var(--spk-2)", arcX: 119, flip: 1, delay: 1.6 },
];

export function MeetingNotesHero() {
  const reduce = useReducedMotion() ?? false;
  return (
    <svg width="164" height="120" viewBox="20 14 120 90" fill="none" aria-hidden="true">
      {PEOPLE.map((p, i) => (
        <g key={i} stroke={p.tint} strokeWidth="3.5" strokeLinecap="round" strokeLinejoin="round">
          <circle cx={p.cx} cy="46" r="10" />
          <path d={`M${p.cx - 18} 88c1.8-10 8.6-16 18-16s16.2 6 18 16`} />
          {[0, 1].map((a) => {
            const r = 6 + a * 6;
            const x = p.arcX;
            const d =
              p.flip < 0
                ? `M${x} ${46 - r}a${r} ${r} 0 0 0 0 ${2 * r}`
                : `M${x} ${46 - r}a${r} ${r} 0 0 1 0 ${2 * r}`;
            return (
              <motion.path
                key={a}
                d={d}
                strokeWidth="2.5"
                initial={reduce ? false : { opacity: 0 }}
                animate={reduce ? { opacity: 0.55 } : { opacity: [0, 0.75, 0.75, 0] }}
                transition={
                  reduce
                    ? undefined
                    : { duration: 1.4, times: [0, 0.2, 0.7, 1], delay: p.delay + a * 0.15, repeat: Infinity, repeatDelay: 1.8 }
                }
              />
            );
          })}
        </g>
      ))}
    </svg>
  );
}
