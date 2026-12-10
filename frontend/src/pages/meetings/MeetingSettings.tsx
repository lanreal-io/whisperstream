import { useEffect, useRef, useState } from "react";
import { AnchoredPopover } from "../../components/AnchoredPopover";
import { Dropdown, type DropdownOption } from "../../components/Dropdown";
import { ModeSelector } from "../../components/ModeSelector";
import { SecondaryButton } from "../../components/SecondaryButton";
import { SettingsGroup } from "../../components/SettingsGroup";
import { SettingsSection as Section } from "../../components/SettingsSection";
import { ShortcutCapture } from "../../components/ShortcutCapture";
import { Toggle } from "../../components/Toggle";
import type { AdvancedCapabilityReport } from "../../lib/advancedCapabilities";
import type { AppConfig } from "../../lib/api/config";
import {
  computerAudioPermissionAction,
  deleteAllMeetingAudio,
  getMeetingAudioStorage,
  getNotesProfiles,
  type MeetingAudioStorage,
  type NotesModelInfo,
  type NotesProfile,
} from "../../lib/api/meetings";
import { formatModelBytes } from "../../lib/format";
import { errorType } from "../../lib/logCapture";
import { meetingShortcutConflict } from "../../lib/shortcutConflict";
import type { AppEvent } from "../../lib/socket/events";
import { ChevronGlyph } from "./icons";
import { AutoRecordDialog, DeleteAllAudioDialog } from "./MeetingDialogs";
import { NotesProfileMenu, WhereBadge } from "./NotesProfileMenu";
import { NotesModelOptions, notesMode, useNotesModelFlow } from "./notesModel";
import { BackLink } from "./ProcessingView";
import { NotesProfileEditor } from "../enhancement/ProfilesSection";
import { useDismiss } from "./ui";

// Meeting settings sub-page, opened from the gear on the Meetings tab. Groups
// follow the accepted prototype: Notes, Capture, Storage and Shortcut. Every row
// edits a config key used for new meetings; the shortcut is the same
// `meeting_shortcut` the Controls row edits. The notes model is separate from
// dictation and defaults to following Enhancement.

export interface MeetingSettingsProps {
  config: AppConfig;
  onConfigChange: (patch: Partial<AppConfig>) => void;
  /** Awaited config write, so the notes choice is saved before its notice is
   *  checked. Default: `onConfigChange`. */
  onCommitConfig?: (patch: Partial<AppConfig>) => Promise<void>;
  onBack: () => void;
  /** Navigate to another tab (Enhancement for profiles, Transcripts for retention). */
  onNavigate: (tab: "enhancement" | "transcripts" | "controls") => void;
  /** Shortcut capture plumbing (the same socket Controls uses). */
  send: (msg: Record<string, unknown>) => boolean;
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  connected: boolean;
  /** False when computer audio can't be captured from the current output device. */
  computerAudioAvailable: boolean;
  /** `computer_audio_permission` from the meeting state (Mac System Audio Recording). */
  computerAudioPermission?: string | null;
  platform?: "mac" | "windows";
  /** App and site routing capabilities, for the profile editor's app list. */
  advancedCapabilities?: AdvancedCapabilityReport | null;
}

/** Device names stay generic for now: meetings use the dictation microphone
 *  and the default output device (owner review item). */
const COMPUTER_DEVICE_LABEL = "Default output device";

/** Meeting audio retention is one picker over two config fields: "Until
 *  processed" is meeting_keep_audio=false; the rest set
 *  meeting_audio_retention_days (0 = Forever). Labels are locked copy. */
export const UNTIL_PROCESSED = "processed";
const AUDIO_WINDOWS: { days: number; label: string }[] = [
  { days: 0, label: "Forever" },
  { days: 365, label: "1 year" },
  { days: 90, label: "90 days" },
  { days: 30, label: "30 days" },
];

export function audioRetentionValue(config: AppConfig): string {
  if (config.meeting_keep_audio === false) return UNTIL_PROCESSED;
  return String(config.meeting_audio_retention_days ?? 0);
}

export function audioRetentionPatch(value: string): Partial<AppConfig> {
  if (value === UNTIL_PROCESSED) return { meeting_keep_audio: false, meeting_audio_retention_days: 0 };
  return { meeting_keep_audio: true, meeting_audio_retention_days: Number(value) };
}

function audioRetentionOptions(config: AppConfig): DropdownOption<string>[] {
  const days = config.meeting_audio_retention_days ?? 0;
  const windows = AUDIO_WINDOWS.some((w) => w.days === days)
    ? AUDIO_WINDOWS
    : [...AUDIO_WINDOWS, { days, label: `${days} ${days === 1 ? "day" : "days"}` }];
  return [
    ...windows.map((w) => ({ value: String(w.days), label: w.label })),
    { value: UNTIL_PROCESSED, label: "Delete after processing", dividerBefore: true },
  ];
}

export function MeetingSettings({
  config,
  onConfigChange,
  onCommitConfig,
  onBack,
  onNavigate,
  send,
  subscribe,
  connected,
  computerAudioAvailable,
  computerAudioPermission = null,
  platform = "windows",
  advancedCapabilities = null,
}: MeetingSettingsProps) {
  const [fetchedProfiles, setProfiles] = useState<NotesProfile[] | null>(null);
  const [defaultId, setDefaultId] = useState("meeting");
  const [editingId, setEditingId] = useState<string | null>(null);
  const [notesModel, setNotesModel] = useState<NotesModelInfo | null>(null);
  const [audioStorage, setAudioStorage] = useState<MeetingAudioStorage | null>(null);
  const [confirmDeleteAll, setConfirmDeleteAll] = useState(false);
  const [deletingAll, setDeletingAll] = useState(false);
  const [deleteAllError, setDeleteAllError] = useState(false);
  const notesFlow = useNotesModelFlow({
    config,
    info: notesModel,
    commit: onCommitConfig ?? ((patch) => onConfigChange(patch)),
    onInfo: (res) => {
      setProfiles(res.profiles);
      setNotesModel(res.notes_model ?? null);
    },
  });
  const draftingOff = notesMode(config, notesModel) === "off";

  useEffect(() => {
    let cancelled = false;
    getNotesProfiles()
      .then((res) => {
        if (cancelled) return;
        setProfiles(res.profiles);
        setDefaultId(res.default_id);
        setNotesModel(res.notes_model ?? null);
      })
      .catch((err) => {
        console.error(`[Meetings] notes profiles fetch failed error_type=${errorType(err)}`);
        if (!cancelled) setProfiles([]);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const loadAudioStorage = useRef<() => void>(() => {});
  loadAudioStorage.current = () => {
    getMeetingAudioStorage()
      .then(setAudioStorage)
      .catch((err) => console.error(`[Meetings] audio storage fetch failed error_type=${errorType(err)}`));
  };
  useEffect(() => {
    loadAudioStorage.current();
    return subscribe((event) => {
      if (event.type === "meetings.changed") loadAudioStorage.current();
    });
  }, [subscribe]);

  const deleteAllAudio = async () => {
    setDeletingAll(true);
    setDeleteAllError(false);
    try {
      await deleteAllMeetingAudio();
      setConfirmDeleteAll(false);
    } catch (err) {
      console.error(`[Meetings] delete all audio failed error_type=${errorType(err)}`);
      setConfirmDeleteAll(false);
      setDeleteAllError(true);
    } finally {
      setDeletingAll(false);
      loadAudioStorage.current();
    }
  };
  const storedMeetings = audioStorage?.meetings ?? 0;

  const micLabel = config.audio_input_device_label || config.audio_input_device || "System default microphone";
  const micOn = config.meeting_capture_mic ?? true;
  const computerOn = (config.meeting_capture_computer ?? true) && computerAudioAvailable;
  const conflict = meetingShortcutConflict(config);
  // The backend list carries each profile's route; names and existence follow
  // the live config, so a rename or delete in the editor shows at once.
  const profiles =
    fetchedProfiles?.flatMap((p) => {
      const current = config.profiles?.find((c) => c.id === p.id);
      return current ? [{ ...p, name: current.name }] : [];
    }) ?? null;
  const configuredId = config.meeting_notes_profile_id || defaultId;
  const selectedId =
    profiles && !profiles.some((p) => p.id === configuredId) ? "meeting" : configuredId;
  const selectedProfile = profiles?.find((p) => p.id === selectedId) ?? null;

  return (
    <div className="space-y-4" data-testid="meeting-settings">
      <BackLink onClick={onBack} />
      <div className="-mt-1.5">
        <h2 className="text-[18px] font-medium text-slate mb-1">Meeting settings</h2>
        <p className="text-[12px] text-steel leading-relaxed">Used for every new meeting.</p>
      </div>

      <div>
        <SettingsGroup first title="Detection" id="meeting-settings-detection">
          <DetectionModeRow
            mode={config.meeting_detection_mode ?? "ask"}
            onChange={(mode) => onConfigChange({ meeting_detection_mode: mode })}
          />
        </SettingsGroup>

        <SettingsGroup title="Notes" id="meeting-settings-notes">
          {/* Don't draft notes dims these two and shows auto-draft off; both
              come back as they were when a model is chosen again. */}
          <Section
            inline
            last
            index={1}
            dimmed={draftingOff}
            title="Draft meeting notes automatically"
            description={
              draftingOff
                ? "Off while notes drafting is off."
                : "When a meeting ends, write notes with the notes model. If enhancement is off, use Draft notes on each meeting."
            }
          >
            <Toggle
              checked={draftingOff ? false : (config.meeting_auto_draft_notes ?? false)}
              disabled={draftingOff}
              onChange={(v) => onConfigChange({ meeting_auto_draft_notes: v })}
              ariaLabel="Draft meeting notes automatically"
            />
          </Section>
          <Section inline last index={2} dimmed={draftingOff} title="Notes profile" description="Writes the summary, decisions and action items with owners.">
            <span className={`flex items-center gap-2 transition-opacity duration-200 ${draftingOff ? "opacity-55" : ""}`}>
              <ProfilePicker
                profiles={profiles}
                selectedId={selectedId}
                onSelect={(id) => onConfigChange({ meeting_notes_profile_id: id })}
                onEdit={() => selectedProfile && setEditingId(selectedProfile.id)}
                onManage={() => onNavigate("enhancement")}
              />
              <SecondaryButton
                type="button"
                disabled={!selectedProfile}
                aria-label={selectedProfile ? `Edit ${selectedProfile.name}` : "Edit notes profile"}
                onClick={() => selectedProfile && setEditingId(selectedProfile.id)}
                className="h-8 px-3.5 rounded-full text-[12.5px] font-medium text-slate whitespace-nowrap"
              >
                Edit
              </SecondaryButton>
            </span>
            {editingId && (
              <NotesProfileEditor
                profileId={editingId}
                onClose={() => setEditingId(null)}
                config={config}
                onConfigChange={onConfigChange}
                subscribe={subscribe}
                send={send}
                connected={connected}
                advancedCapabilities={advancedCapabilities}
              />
            )}
          </Section>
          <div className="py-3" data-testid="meeting-settings-notes-model">
            <div id="meeting-settings-notes-model-title" className="text-[13px] font-medium text-slate">
              Notes model
            </div>
            <div className="text-[11px] text-steel mt-0.5">
              {notesModel?.lockdown
                ? "Lockdown drafts notes on this device."
                : "Drafts the summary, decisions and action items. Dictation keeps its own model."}
            </div>
            <NotesModelOptions
              config={config}
              info={notesModel}
              selected={notesModel ? notesMode(config, notesModel) : null}
              onSelect={(mode) => void notesFlow.select(mode)}
              onChangeModel={() => void notesFlow.openDialog()}
              labelledBy="meeting-settings-notes-model-title"
            />
            {notesFlow.elements}
          </div>
        </SettingsGroup>

        <SettingsGroup title="Capture" id="meeting-settings-capture">
          <Section inline last index={4} title="Microphone" description="Your voice, and anyone in the room with you.">
            <span className="flex items-center gap-3">
              <DeviceLabel>{micLabel}</DeviceLabel>
              <Toggle checked={micOn} onChange={(v) => onConfigChange({ meeting_capture_mic: v })} ariaLabel="Microphone" />
            </span>
          </Section>
          <Section
            inline
            last
            index={5}
            title="Computer audio"
            description={
              computerAudioAvailable
                ? "Other people on calls."
                : platform === "mac"
                  ? "Needs macOS 14.2 or later."
                  : "Not available from your current output device."
            }
          >
            <span className="flex items-center gap-3">
              <DeviceLabel>{COMPUTER_DEVICE_LABEL}</DeviceLabel>
              <Toggle
                checked={computerOn}
                onChange={(v) => onConfigChange({ meeting_capture_computer: v })}
                disabled={!computerAudioAvailable}
                ariaLabel="Computer audio"
              />
            </span>
          </Section>
          {computerOn && <ComputerAudioAccess permission={computerAudioPermission} />}
        </SettingsGroup>

        <SettingsGroup title="Storage" id="meeting-settings-storage">
          <Section
            inline
            last
            index={6}
            title="Keep meeting audio"
            description="Used for playback and fixing speakers. Transcripts and notes stay until you delete them."
          >
            <Dropdown
              value={audioRetentionValue(config)}
              options={audioRetentionOptions(config)}
              onChange={(v) => onConfigChange(audioRetentionPatch(v))}
              ariaLabel="Keep meeting audio"
              triggerClassName="w-[160px]"
            />
          </Section>
          <Section
            inline
            last
            index={7}
            title="Audio on this device"
            description={
              audioStorage === null
                ? ""
                : storedMeetings === 0
                  ? "No meeting audio stored."
                  : `${formatModelBytes(audioStorage.bytes)} · ${storedMeetings} ${storedMeetings === 1 ? "meeting" : "meetings"}. About 230 MB per recorded hour.`
            }
          >
            <SecondaryButton
              type="button"
              onClick={() => setConfirmDeleteAll(true)}
              disabled={storedMeetings === 0 || deletingAll}
              className="h-7 px-3 text-[12px] whitespace-nowrap hover:text-rose disabled:opacity-50"
            >
              Delete all audio
            </SecondaryButton>
          </Section>
          {deleteAllError && (
            <div className="text-[11px] text-steel -mt-2 pb-3" role="status">
              Couldn't delete the audio. Try again.
            </div>
          )}
          {confirmDeleteAll && (
            <DeleteAllAudioDialog
              meetings={storedMeetings}
              busy={deletingAll}
              onConfirm={() => void deleteAllAudio()}
              onCancel={() => setConfirmDeleteAll(false)}
            />
          )}
        </SettingsGroup>

        <SettingsGroup title="Shortcut" id="meeting-settings-shortcut">
          <Section inline last index={8} title="Start meeting" description="Start or end a meeting">
            <ShortcutCapture
              value={config.meeting_shortcut ?? ""}
              onChange={(keys) => onConfigChange({ meeting_shortcut: keys })}
              send={send}
              subscribe={subscribe}
              connected={connected}
              captureTarget="meeting"
              clearAriaLabel="Clear meeting shortcut"
            />
          </Section>
          {conflict && <div className="text-[11px] text-steel -mt-2 pb-3">{conflict}</div>}
        </SettingsGroup>
      </div>
    </div>
  );
}

/** Mac System Audio Recording: what to do when computer audio isn't allowed.
 *  Shown under the Computer audio row, like the shortcut conflict line. */
export function ComputerAudioAccess({ permission }: { permission: string | null }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const needsRequest = permission === "not-determined";
  const needsSettings = permission === "denied" || permission === "restricted" || permission === "unknown";
  if (!needsRequest && !needsSettings) return null;

  const message = needsRequest
    ? "Allow computer audio recording so Whisperstream can hear the other people on a call."
    : permission === "unknown"
      ? "If the other side of a call is missing, allow Whisperstream under System Audio Recording Only."
      : "Computer audio recording is off for Whisperstream. Turn it on under System Audio Recording Only.";
  const action = needsRequest ? "request" : "open-settings";

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      const outcome = await computerAudioPermissionAction(action);
      if (outcome.status === "failed") {
        setError(action === "request" ? "Couldn't ask macOS for access. Try again." : "Couldn't open System Settings. Open it from the Apple menu.");
      }
    } catch (err) {
      console.error(`[Meetings] computer audio permission action failed error_type=${errorType(err)}`);
      setError("Couldn't reach Whisperstream. Try again.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="flex items-center justify-between gap-3 -mt-2 pb-3" data-testid="computer-audio-access">
      <div className="text-[11px] text-steel leading-relaxed">
        {message}
        {error && <span className="block text-rose">{error}</span>}
      </div>
      <SecondaryButton
        type="button"
        disabled={busy}
        onClick={() => void run()}
        className="h-7 px-3 rounded-full text-[12px] font-medium text-slate whitespace-nowrap shrink-0"
      >
        {busy && needsRequest ? "Waiting for macOS" : needsRequest ? "Allow access" : "Open System Settings"}
      </SecondaryButton>
    </div>
  );
}

function DeviceLabel({ children }: { children: string }) {
  return <span className="max-w-[200px] truncate text-[12px] text-steel">{children}</span>;
}

function ProfilePicker({
  profiles,
  selectedId,
  onSelect,
  onEdit,
  onManage,
}: {
  profiles: NotesProfile[] | null;
  selectedId: string;
  onSelect: (id: string) => void;
  onEdit: () => void;
  onManage: () => void;
}) {
  const [open, setOpen] = useState(false);
  const btnRef = useRef<HTMLSpanElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  useDismiss(open, [btnRef, panelRef], () => setOpen(false));
  const profile = profiles?.find((p) => p.id === selectedId) ?? null;
  return (
    <>
      <span ref={btnRef} className="inline-flex">
        <SecondaryButton
          type="button"
          aria-haspopup="menu"
          aria-expanded={open}
          aria-label={profile ? `Notes profile, ${profile.name}` : "Notes profile"}
          disabled={profiles === null}
          onClick={() => setOpen((o) => !o)}
          className="inline-flex items-center gap-1.5 h-8 pl-3 pr-2.5 rounded-full text-[12.5px] font-medium text-slate whitespace-nowrap"
        >
          {profile?.name ?? "Meeting notes"}
          {profile && <WhereBadge profile={profile} />}
          <span className="text-steel">
            <ChevronGlyph size={11} />
          </span>
        </SecondaryButton>
      </span>
      {open && (
        <AnchoredPopover anchorRef={btnRef} align="right" width={290} gap={6}>
          <NotesProfileMenu
            panelRef={panelRef}
            profiles={profiles}
            selectedId={selectedId}
            onSelect={(id) => {
              onSelect(id);
              setOpen(false);
            }}
            onEdit={() => {
              setOpen(false);
              onEdit();
            }}
            onManage={() => {
              setOpen(false);
              onManage();
            }}
          />
        </AnchoredPopover>
      )}
    </>
  );
}

export type DetectionMode = "auto" | "ask" | "off";

export const DETECTION_OPTIONS: { value: DetectionMode; label: string }[] = [
  { value: "auto", label: "Record automatically" },
  { value: "ask", label: "Ask first" },
  { value: "off", label: "Do nothing" },
];

/** "When a meeting starts": Record automatically saves only after the
 *  one-time confirmation's Turn on; Cancel keeps the previous mode. */
function DetectionModeRow({
  mode,
  onChange,
}: {
  mode: DetectionMode;
  onChange: (mode: DetectionMode) => void;
}) {
  const [confirming, setConfirming] = useState(false);
  return (
    <div className="py-3" data-testid="meeting-settings-detection-mode">
      <Section
        index={0}
        title="When a meeting starts"
        description="Works with Zoom, Teams, Google Meet, Slack, FaceTime and Webex."
      >
        <ModeSelector
          value={mode}
          options={DETECTION_OPTIONS}
          ariaLabel="When a meeting starts"
          onChange={(next) => {
            if (next === mode) return;
            if (next === "auto") setConfirming(true);
            else onChange(next);
          }}
        />
        {mode === "off" && (
          <div className="text-[11px] text-steel mt-2" aria-live="polite">
            Start meetings yourself from the tray or your meeting shortcut.
          </div>
        )}
      </Section>
      {confirming && (
        <AutoRecordDialog
          onConfirm={() => {
            setConfirming(false);
            onChange("auto");
          }}
          onCancel={() => setConfirming(false)}
        />
      )}
    </div>
  );
}
