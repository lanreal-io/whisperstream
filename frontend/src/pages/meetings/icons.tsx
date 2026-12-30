// Meeting glyphs from the accepted prototype (16px grid, currentColor).
// Sidebar keeps its own MeetingsIcon copy of `people`, like the other tabs.

import { GearIcon } from "../../components/SettingsPopover";

type P = { className?: string; size?: number };

function Svg({ className, size = 14, children, fill = "none", sw = 1.5 }: P & { children: React.ReactNode; fill?: string; sw?: number }) {
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill={fill}
      stroke={fill === "none" ? "currentColor" : undefined}
      strokeWidth={fill === "none" ? sw : undefined}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
    >
      {children}
    </svg>
  );
}

export const PeopleGlyph = (p: P) => (
  <Svg {...p}>
    <circle cx="5.5" cy="5.5" r="2.25" />
    <path d="M1.75 13c.4-2.2 1.9-3.5 3.75-3.5S8.85 10.8 9.25 13" />
    <circle cx="11" cy="5" r="1.9" />
    <path d="M10.2 9.2c.3-.1.5-.1.8-.1 1.6 0 2.9 1.2 3.25 3.4" />
  </Svg>
);
export const MicGlyph = (p: P) => (
  <Svg {...p}>
    <rect x="5.5" y="1.5" width="5" height="7.5" rx="2.5" />
    <path d="M3.5 7.5a4.5 4.5 0 009 0" />
    <line x1="8" y1="12" x2="8" y2="14" />
    <line x1="5.5" y1="14" x2="10.5" y2="14" />
  </Svg>
);
export const SpeakerGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M2.5 6h2.5l3.5-3v10L5 10H2.5z" />
    <path d="M11 5.5a3.5 3.5 0 010 5" />
    <path d="M12.8 3.8a6 6 0 010 8.4" />
  </Svg>
);
export const ShieldGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M8 1.8l5 2v4c0 3.2-2.2 5.3-5 6.4-2.8-1.1-5-3.2-5-6.4v-4z" />
  </Svg>
);
export const SearchGlyph = (p: P) => (
  <Svg {...p}>
    <circle cx="7" cy="7" r="4.5" />
    <line x1="10.5" y1="10.5" x2="14" y2="14" />
  </Svg>
);
// The app's one toothed gear (SettingsPopover); radial spokes read as a sun.
export const GearGlyph = ({ size = 14, className }: P) => <GearIcon size={size} className={className} />;
export const BackGlyph = (p: P) => (
  <Svg {...p} sw={1.6}>
    <path d="M10 3L5 8l5 5" />
  </Svg>
);
export const PencilGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M11 2.5l2.5 2.5L6 12.5 3 13l.5-3z" />
  </Svg>
);
export const PlayOutlineGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M5 3v10l8-5z" />
  </Svg>
);
export const StopGlyph = (p: P) => (
  <Svg {...p} fill="currentColor">
    <rect x="3.5" y="3.5" width="9" height="9" rx="2" />
  </Svg>
);
export const SwapGlyph = (p: P) => (
  <Svg {...p}>
    <circle cx="6" cy="5" r="2.3" />
    <path d="M2 13c.4-2.2 1.9-3.4 4-3.4" />
    <path d="M10 9.5h4.5M12.5 7.5l2 2-2 2" />
  </Svg>
);
/** Split a turn: a cut line between two outward chevrons. */
export const SplitGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M8 2.5v11" />
    <path d="M5 5.5 2.5 8 5 10.5M11 5.5l2.5 2.5-2.5 2.5" />
  </Svg>
);
export const EditTextGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M2.5 4.5h6M2.5 8h4.5M2.5 11.5h3.5" />
    <path d="M12 3.5v9M10.5 3.5h3M10.5 12.5h3" />
  </Svg>
);
export const ExportGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M8 2v8M5 5l3-3 3 3" />
    <path d="M3 9.5V13h10V9.5" />
  </Svg>
);
export const CheckGlyph = (p: P) => (
  <Svg {...p} sw={2.2}>
    <path d="M3.5 8.5l3 3 6-7" />
  </Svg>
);
export const MergeGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M3 2.5v3c0 2 1.5 3 5 3s5 1 5 3v2" />
    <path d="M13 2.5v3c0 1.4-.8 2.3-2.5 2.7" />
    <path d="M11 11.5l2 2 2-2" />
  </Svg>
);
export const SparkleGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M8 2l1.4 3.6L13 7l-3.6 1.4L8 12l-1.4-3.6L3 7l3.6-1.4z" />
  </Svg>
);
export const InfoGlyph = (p: P) => (
  <Svg {...p}>
    <circle cx="8" cy="8" r="6.5" />
    <line x1="8" y1="7.5" x2="8" y2="11.5" />
    <circle cx="8" cy="5" r="0.5" fill="currentColor" />
  </Svg>
);
export const WarnGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M8 2l6.5 11.5h-13z" />
    <line x1="8" y1="6.5" x2="8" y2="9.5" />
    <circle cx="8" cy="11.6" r="0.4" fill="currentColor" />
  </Svg>
);
export const NoteGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M3 2.5h7l3 3v8H3z" />
    <line x1="5.5" y1="8" x2="10.5" y2="8" />
    <line x1="5.5" y1="10.5" x2="9" y2="10.5" />
  </Svg>
);
export const ChevronGlyph = (p: P) => (
  <Svg {...p} sw={1.6}>
    <path d="M4 6l4 4 4-4" />
  </Svg>
);
export const LinkGlyph = (p: P) => (
  <Svg {...p} sw={1.6}>
    <path d="M5 11l6-6M6 5h5v5" />
  </Svg>
);
export const PlusGlyph = (p: P) => (
  <Svg {...p} sw={1.6}>
    <line x1="8" y1="3" x2="8" y2="13" />
    <line x1="3" y1="8" x2="13" y2="8" />
  </Svg>
);
export const WaveGlyph = (p: P) => (
  <Svg {...p}>
    <line x1="3" y1="6" x2="3" y2="10" />
    <line x1="6" y1="3.5" x2="6" y2="12.5" />
    <line x1="9" y1="5" x2="9" y2="11" />
    <line x1="12" y1="7" x2="12" y2="9" />
  </Svg>
);
export const EnhanceGlyph = SparkleGlyph;

export const TrashGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M2.75 4.5h10.5" />
    <path d="M6.25 4.5V3.4c0-.5.4-.9.9-.9h1.7c.5 0 .9.4.9.9v1.1" />
    <path d="M4.2 4.5l.5 7.6c.05.8.7 1.4 1.5 1.4h3.6c.8 0 1.45-.6 1.5-1.4l.5-7.6" />
    <path d="M6.75 7v4M9.25 7v4" />
  </Svg>
);
/** Show one speaker's turns only. */
export const FilterGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M2.5 3.5h11L9.25 8.6v3.9l-2.5 1.2V8.6z" />
  </Svg>
);
export const CloseGlyph = (p: P) => (
  <Svg {...p}>
    <path d="M4.5 4.5l7 7M11.5 4.5l-7 7" />
  </Svg>
);
