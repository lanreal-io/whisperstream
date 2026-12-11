import { motion, useReducedMotion } from "framer-motion";
import { WHISPERSTREAM_MARK_D as MARK_D } from "../../whisperstreamMark";

/* Stream-1 hero: the Whisperstream logo mark itself (the frost DNA/infinity
   ribbon), gently breathing over a soft frost glow and flanked by two small
   frost satellite sparks - the same centered brand-mark idiom as the Gemini
   hero, but carrying our own identity (these are Whisperstream's own fine-tuned
   local models). The mark is an inline vector filled with a theme-token frost
   gradient, so it recolors correctly in Light and Dark. The same path ships as
   the portable master asset at frontend/src/assets/logo.svg. Animated by
   default; a static composition under reduced motion. */


const breathe = {
  animate: { opacity: [0.85, 1, 0.85], scale: [0.965, 1, 0.965] },
  transition: { duration: 3.6, repeat: Infinity, ease: "easeInOut" as const },
};

const spark = {
  animate: { opacity: [0.35, 0.9, 0.35], scale: [0.8, 1, 0.8] },
  transition: { duration: 3.6, repeat: Infinity, ease: "easeInOut" as const, delay: 1.2 },
};

export function Stream1Hero() {
  const reduce = useReducedMotion() ?? false;
  return (
    <div
      className="relative flex h-[120px] w-[172px] items-center justify-center"
      aria-hidden="true"
    >
      {/* Frost satellite sparks (theme-token fills, no raw literals). */}
      <svg
        width="172"
        height="120"
        viewBox="0 0 172 120"
        fill="none"
        className="pointer-events-none absolute inset-0"
      >
        <motion.circle
          cx="24"
          cy="32"
          r="3"
          fill="var(--color-frost)"
          style={{ transformOrigin: "24px 32px" }}
          {...(reduce ? {} : spark)}
        />
        <motion.circle
          cx="150"
          cy="90"
          r="2.5"
          fill="var(--color-frost-deep)"
          style={{ transformOrigin: "150px 90px" }}
          {...(reduce
            ? {}
            : { ...spark, transition: { ...spark.transition, delay: 2.4 } })}
        />
      </svg>

      {/* The Whisperstream logo mark - the graphic. */}
      <motion.svg
        width="132"
        height="74"
        viewBox="0 0 550.64 307.24"
        fill="none"
        className="relative"
        style={{
          transformOrigin: "center",
          opacity: reduce ? 0.95 : undefined,
          filter:
            "drop-shadow(0 4px 16px color-mix(in srgb, var(--color-frost-deep) 45%, transparent))",
        }}
        {...(reduce ? {} : breathe)}
      >
        <defs>
          <linearGradient id="spotlight-stream1-mark" x1="0" y1="0" x2="1" y2="0.35">
            <stop offset="0" stopColor="var(--color-frost-light)" />
            <stop offset="0.5" stopColor="var(--color-frost)" />
            <stop offset="1" stopColor="var(--color-frost-deep)" />
          </linearGradient>
        </defs>
        <path d={MARK_D} fill="url(#spotlight-stream1-mark)" />
      </motion.svg>
    </div>
  );
}
