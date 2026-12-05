import type { NotesProfile } from "../../lib/api/meetings";
import { EnhanceGlyph, PencilGlyph } from "./icons";
import { providerLabel } from "./meetingFormat";
import { MenuItem, MenuSeparator, popSurface } from "./ui";

// The notes-profile menu shared by the meeting's "Drafted by" control and the
// Notes profile row in Meeting settings. Page-private.

export function profileWhere(profile: Pick<NotesProfile, "kind">): "Local" | "Cloud" {
  return profile.kind === "cloud" ? "Cloud" : "Local";
}

/** The small Local/Cloud badge. */
export function WhereBadge({ profile }: { profile: Pick<NotesProfile, "kind"> }) {
  return (
    <span
      className="font-display text-[9px] font-semibold tracking-[0.08em] uppercase text-steel px-1.5 py-px rounded-full"
      style={{ border: "1px solid var(--border-hairline-steel)" }}
    >
      {profileWhere(profile)}
    </span>
  );
}

export function NotesProfileMenu({
  panelRef,
  profiles,
  selectedId,
  onSelect,
  onEdit,
  onManage,
}: {
  panelRef: React.RefObject<HTMLDivElement | null>;
  profiles: NotesProfile[] | null;
  selectedId: string;
  onSelect: (id: string) => void;
  /** Opens the notes profile editor for the selected profile, in place. */
  onEdit?: () => void;
  /** Leaves for Enhancement, where profiles are created. */
  onManage: () => void;
}) {
  const selected = profiles?.find((p) => p.id === selectedId) ?? null;
  return (
    <div ref={panelRef} role="menu" aria-label="Draft notes with" className="p-2" style={popSurface} data-ui-qa-floating="notes-profile-menu">
      <div className="text-[13px] font-medium text-slate px-2 pt-1 pb-1.5">Draft notes with</div>
      {(profiles ?? []).map((p) => (
        <MenuItem key={p.id} role="menuitemradio" selected={p.id === selectedId} onClick={() => onSelect(p.id)}>
          <span className="flex-1 min-w-0">
            {p.name}
            <span className="block text-[11px] text-steel mt-px">
              {!p.usable && p.reason === "insufficient_memory"
                ? "Not enough memory right now."
                : p.kind === "cloud"
                  ? `Sends the transcript to ${providerLabel(p.provider)}.`
                  : "Runs on this device."}
            </span>
          </span>
          <WhereBadge profile={p} />
        </MenuItem>
      ))}
      {onEdit && selected && (
        <>
          <MenuSeparator />
          <MenuItem onClick={onEdit}>
            <span className="text-steel">
              <PencilGlyph size={13} />
            </span>
            <span className="flex-1 min-w-0">
              Edit style
              <span className="block text-[11px] text-steel mt-px">Change how {selected.name} writes notes.</span>
            </span>
          </MenuItem>
        </>
      )}
      <MenuSeparator />
      <button
        type="button"
        role="menuitem"
        onClick={onManage}
        className="w-full flex items-center gap-2 px-2 py-1.5 rounded-[10px] text-[11.5px] text-left text-steel cursor-pointer hover:text-slate hover:bg-[color-mix(in_srgb,var(--color-frost)_12%,transparent)]"
      >
        <EnhanceGlyph size={12} />
        Create or manage profiles in Enhancement
      </button>
    </div>
  );
}
