import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnchoredPopover } from "../../components/AnchoredPopover";
import { HoverTooltip } from "../../components/HoverTooltip";
import { CopyGlyph } from "../../components/CopyGlyph";
import { PrimaryButton } from "../../components/PrimaryButton";
import { SecondaryButton } from "../../components/SecondaryButton";
import { WaveformPlayer } from "../../components/WaveformPlayer";
import type { AdvancedCapabilityReport } from "../../lib/advancedCapabilities";
import { NotesProfileEditor } from "../enhancement/ProfilesSection";
import type { AppConfig } from "../../lib/api/config";
import {
  deleteMeeting,
  deleteMeetingAudio,
  draftNotes,
  fetchMeetingFile,
  getNotesProfiles,
  meetingAudioUrl,
  meetingExportUrl,
  meetingPlaybackUrl,
  MeetingApiError,
  mergeSpeakers,
  patchMeeting,
  assignWords,
  reassignTurn,
  editTurn,
  undoEditTurn,
  speakerSuggestions,
  recordNotesConsent,
  renameSpeaker,
  undoMerge,
  type MeetingRecord,
  type MeetingStateSnapshot,
  type NotesModelInfo,
  type NotesProfile,
  type NotesSection,
  type NotesSectionId,
} from "../../lib/api/meetings";
import { errorType } from "../../lib/logCapture";
import { saveBlob } from "../../lib/saveBlob";
import type { AppEvent } from "../../lib/socket/events";
import { ExportGlyph, NoteGlyph, PencilGlyph, SwapGlyph, TrashGlyph, WaveGlyph } from "./icons";
import { EditableTitle } from "./EditableTitle";
import { aiNotesPrompt } from "./aiPrompt";
import { copyRich, hasDraftedNotes, notesHtml, notesMarkdown, transcriptPlainText } from "./meetingClipboard";
import { DeleteAudioDialog, DeleteMeetingDialog, MergeSpeakersDialog, NotesConsentDialog, RedraftConfirmDialog, mergedLabel } from "./MeetingDialogs";
import {
  formatClock,
  formatMeetingLength,
  formatMeetingWhen,
  hasNoSpeech,
  micSpeakerIds,
  orderedSpeakers,
  providerLabel,
  speakerAt,
  speakerNames,
  speakerShares,
  speakersWithTurns,
  speakerTint,
  turnCount,
  turnIndexAt,
  turnPeaks,
  turnText,
  spkVar,
} from "./meetingFormat";
import { failureText } from "./MeetingsList";
import { NoSpeechCard, NotesView, type NotesBannerContent, type NotesProblem } from "./NotesView";
import { currentChoiceView, notesMode, suggestionDismissId, useNotesModelFlow } from "./notesModel";
import { BackLink } from "./ProcessingView";
import { SpeakerCard, SpeakerFilterPill, SpeakerRow } from "./SpeakerRename";
import { ASSIGN_SPEAKER, EMPTY_TURN_ERROR, RenameField, TranscriptTurns, splitSpan, type TurnEdit } from "./TranscriptTurns";
import { Banner, MenuItem, SpeakerDot, popSurface, smallButton, useDismiss, type ToastState } from "./ui";

// Finished meeting: Notes (default) and Transcript tabs, speaker rename /
// merge (with undo) / reassign, playback with click-to-seek, notes drafting
// and redraft, copy and export. Meeting content is never logged.

export interface MeetingDetailProps {
  record: MeetingRecord;
  state: MeetingStateSnapshot | null;
  config: AppConfig;
  /** For the in-place notes profile editor (Edit style). */
  editor?: {
    onConfigChange: (patch: Partial<AppConfig>) => void;
    send: (msg: Record<string, unknown>) => boolean;
    connected: boolean;
    advancedCapabilities?: AdvancedCapabilityReport | null;
  };
  /** Saves a config patch now (the notes model suggestion and its dismissal). */
  onCommitConfig?: (patch: Partial<AppConfig>) => Promise<void>;
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  onBack: () => void;
  onRefresh: () => Promise<void>;
  onToast: (toast: Omit<ToastState, "id">) => void;
  onNavigate: (tab: "enhancement" | "transcripts") => void;
  onOpenSettings: () => void;
  /** The meeting was deleted; leave its page. */
  onDeleted: () => void;
  /** A delete started (true) or failed (false); the page stops refetching
   *  meanwhile, since the deletion's change event can beat the response. */
  onDeleting?: (pending: boolean) => void;
}

const SAVE_FAILED = "Couldn't save that change. Try again.";

/** The banner for a `meeting.notes` failure. Known reasons get their own
 *  message; a cancelled draft (deleted or shut down) shows nothing. */
function notesProblemFor(error: string | undefined): NotesProblem {
  switch (error) {
    case "insufficient_memory":
    case "no_transcript":
    case "needs_customizable_model":
    case "enhancement_unavailable":
    case "notes_model_unavailable":
    case "notes_off":
    case "enhancement_cannot_draft":
    case "provider_quota":
    case "provider_model_unavailable":
    case "provider_key_rejected":
      return error;
    case "cancelled":
      return null;
    default:
      return "failed";
  }
}

function fileStem(record: MeetingRecord): string {
  const d = new Date(record.created_at);
  const pad = (n: number) => n.toString().padStart(2, "0");
  const date = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const title = record.title.trim().replace(/[<>:"/\\|?*\u0000-\u001f]+/g, " ").replace(/\s+/g, " ").trim().slice(0, 80);
  return title ? `${title} ${date}` : `meeting-${date}`;
}

export function MeetingDetail({
  record,
  state,
  config,
  editor,
  onCommitConfig,
  subscribe,
  onBack,
  onRefresh,
  onToast,
  onNavigate,
  onOpenSettings,
  onDeleted,
  onDeleting,
}: MeetingDetailProps) {
  const id = record.id;
  const loadAudioUrl = useCallback(() => meetingPlaybackUrl(id), [id]);
  // A meeting with no notes yet (none drafted, none written, none being
  // drafted, no failed draft to explain) opens on its transcript rather than
  // an empty notes page.
  const startView = (r: MeetingRecord): "notes" | "transcript" =>
    hasDraftedNotes(r) || r.notes.trim() || r.notes_status === "drafting" || r.notes_status === "failed"
      ? "notes"
      : "transcript";
  const [view, setView] = useState<"notes" | "transcript">(() => startView(record));
  const [viewFor, setViewFor] = useState(id);
  if (viewFor !== id) {
    setViewFor(id);
    setView(startView(record));
  }
  const [profiles, setProfiles] = useState<NotesProfile[] | null>(null);
  const [notesModel, setNotesModel] = useState<NotesModelInfo | null>(null);
  const [suggestionBusy, setSuggestionBusy] = useState(false);
  const [suggestionHidden, setSuggestionHidden] = useState(false);
  const [selectedProfileId, setSelectedProfileId] = useState<string>(
    record.profile_id || config.meeting_notes_profile_id || "meeting",
  );
  const [drafting, setDrafting] = useState(record.notes_status === "drafting");
  const [progress, setProgress] = useState<{ done: number; total: number } | null>(null);
  const [problem, setProblem] = useState<NotesProblem>(record.notes_status === "failed" ? "failed" : null);
  const [redraft, setRedraft] = useState<NotesSectionId[] | null>(null);
  const [consent, setConsent] = useState<{ provider: string; model: string; lines: string[] } | null>(null);
  const [consentBusy, setConsentBusy] = useState(false);
  const [rename, setRename] = useState<{ id: string; anchor: HTMLElement } | null>(null);
  // Transcript filter: one speaker's turns only (null shows everyone).
  const [only, setOnly] = useState<string | null>(null);
  const [mergeSource, setMergeSource] = useState<string | null>(null);
  // Change-speaker menu. ``range`` (inclusive word indices) means it changes
  // those words only; without it, the whole turn.
  const [reassign, setReassign] = useState<{
    index: number;
    anchor: HTMLElement;
    range?: [number, number];
    /** A split of the edited text at these offsets (Edit mode). */
    split?: { text: string; start: number; end: number; count: number };
  } | null>(null);
  const [edit, setEdit] = useState<TurnEdit | null>(null);
  const [nameSuggestions, setNameSuggestions] = useState<string[]>([]);
  // Selected text in a turn: a small Assign speaker pill over it.
  const [pill, setPill] = useState<{ index: number; range: [number, number]; rect: DOMRect } | null>(null);
  const [exportOpen, setExportOpen] = useState(false);
  const [seek, setSeek] = useState<{ seconds: number; nonce: number; play?: boolean } | null>(null);
  const [flash, setFlash] = useState<number | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [editingProfileId, setEditingProfileId] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);
  const [confirmDeleteAudio, setConfirmDeleteAudio] = useState(false);
  const [deletingAudio, setDeletingAudio] = useState(false);
  const pendingJump = useRef<number | null>(null);
  // Drafting is order-independent: a fast terminal `meeting.notes` event can
  // arrive before the 202 from POST /draft-notes. `draftRequest` numbers each
  // request; `terminalFor` records the latest request a terminal event has
  // already answered, so a late 202 never turns "Drafting notes..." back on.
  const draftRequest = useRef(0);
  const terminalFor = useRef(0);

  const busy = (record.state !== "ready" && record.state !== "failed") || state?.processing?.meeting_id === id;
  const allSpeakers = useMemo(() => orderedSpeakers(record.speakers, record.turns), [record]);
  const names = useMemo(() => speakerNames(allSpeakers), [allSpeakers]);
  const tints = useMemo(() => Object.fromEntries(allSpeakers.map((s, i) => [s.id, speakerTint(s.id, i)])), [allSpeakers]);
  // Speakers with no turns left stay in the record but are hidden from chips,
  // menus and counts.
  const speakers = useMemo(() => speakersWithTurns(allSpeakers, record.turns), [allSpeakers, record]);
  const noSpeech = (record.state === "ready" || record.state === "failed") && hasNoSpeech(record.turns);
  const shares = useMemo(() => speakerShares(record.turns), [record]);
  const mic = useMemo(() => micSpeakerIds(record.turns), [record]);
  const drafted = hasDraftedNotes(record);
  // A filtered speaker that no longer has turns (merged away, every turn
  // reassigned) clears the filter.
  const shownOnly = only && speakers.some((s) => s.id === only) ? only : null;
  const profileName = profiles?.find((p) => p.id === selectedProfileId)?.name ?? "Meeting notes";

  useEffect(() => {
    if (record.profile_id) setSelectedProfileId(record.profile_id);
  }, [record.profile_id]);
  useEffect(() => {
    if (record.notes_status === "drafting") setDrafting(true);
    else if (record.notes_status === "ready") setDrafting(false);
  }, [record.notes_status]);

  const loadProfiles = useCallback(
    (isCancelled: () => boolean = () => false) =>
      getNotesProfiles()
        .then((res) => {
          if (isCancelled()) return;
          setProfiles(res.profiles);
          setNotesModel(res.notes_model ?? null);
          if (!record.profile_id && !res.profiles.some((p) => p.id === config.meeting_notes_profile_id)) {
            setSelectedProfileId(res.default_id);
          }
        })
        .catch((err) => {
          console.error(`[Meetings] notes profiles failed error_type=${errorType(err)}`);
          if (!isCancelled()) setProfiles([]);
        }),
    // Reads the latest record/config through the closure at call time.
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [id, record.profile_id, config.meeting_notes_profile_id],
  );

  useEffect(() => {
    let cancelled = false;
    void loadProfiles(() => cancelled);
    return () => {
      cancelled = true;
    };
    // Profiles load once per meeting page.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  // The notes model suggestion: shown where notes are read, until used or dismissed.
  const suggestion = notesModel?.suggestion ?? null;
  const showSuggestion =
    !!suggestion &&
    !!onCommitConfig &&
    !suggestionHidden &&
    !(config.dismissed_offer_ids ?? []).includes(suggestionDismissId(suggestion));
  // Notes model changes from the suggestion, the Gemma banner and the Drafted
  // by chip: only the notes fields change, with their consents (notesModel.tsx).
  const notesFlow = useNotesModelFlow({
    config,
    info: notesModel,
    commit: (patch) => onCommitConfig?.(patch),
    onInfo: (res) => {
      setProfiles(res.profiles);
      setNotesModel(res.notes_model ?? null);
    },
    onApplied: () => {
      setSuggestionHidden(true);
      void loadProfiles();
    },
  });
  const acceptSuggestion = async () => {
    if (!suggestion) return;
    setSuggestionBusy(true);
    try {
      if (await notesFlow.useTarget({ provider: suggestion.provider, model: suggestion.model })) {
        onToast({ message: `Notes model set to ${suggestion.label}` });
      }
    } catch (err) {
      console.error(`[Meetings] notes model change failed error_type=${errorType(err)}`);
      onToast({ message: "Couldn't change the notes model. Try again." });
    } finally {
      setSuggestionBusy(false);
    }
  };
  // Notes Gemma drafted carry a reliability warning until hidden for this
  // meeting; it takes the suggestion's slot (never both) and offers the
  // recommended notes model, connecting it in place when there is no key.
  const [gemmaWarningHidden, setGemmaWarningHidden] = useState(false);
  const recommended = notesModel && !notesModel.lockdown ? notesModel.recommended : null;
  const showGemmaWarning =
    record.drafted_with?.provider === "local" && !record.notes_warning_dismissed && !gemmaWarningHidden;
  const applyRecommended = async () => {
    if (!recommended) return;
    setSuggestionBusy(true);
    try {
      // Without a key this opens Change notes model on it, key field ready.
      if (await notesFlow.useTarget({ provider: recommended.provider, model: recommended.model })) {
        onToast({ message: `Notes model set to ${recommended.label}` });
      }
    } catch (err) {
      console.error(`[Meetings] notes model change failed error_type=${errorType(err)}`);
      onToast({ message: "Couldn't change the notes model. Try again." });
    } finally {
      setSuggestionBusy(false);
    }
  };
  // The latest render's notes choice, for the toast after a change saves.
  const currentChoiceViewRef = useRef("");
  currentChoiceViewRef.current = currentChoiceView(config, notesModel).name;
  const notesChanged = (ok: boolean) => {
    if (ok) onToast({ message: `Notes model set to ${currentChoiceViewRef.current}` });
  };
  const selectNotesMode = async (mode: "model" | "enhancement" | "off") => {
    try {
      notesChanged(await notesFlow.select(mode));
    } catch (err) {
      console.error(`[Meetings] notes model change failed error_type=${errorType(err)}`);
      onToast({ message: "Couldn't change the notes model. Try again." });
    }
  };
  const changeNotesModel = async () => {
    try {
      notesChanged(await notesFlow.openDialog());
    } catch (err) {
      console.error(`[Meetings] notes model change failed error_type=${errorType(err)}`);
      onToast({ message: "Couldn't change the notes model. Try again." });
    }
  };
  const dismissGemmaWarning = () => {
    setGemmaWarningHidden(true);
    patchMeeting(id, { notes_warning_dismissed: true }).catch((err) => {
      console.error(`[Meetings] notes warning dismiss failed error_type=${errorType(err)}`);
    });
  };
  const notesBanner: NotesBannerContent | null = showGemmaWarning
    ? {
        kind: "gemma",
        // No offer once notes already use the recommended model.
        label:
          recommended &&
          !suggestionHidden &&
          !(
            notesMode(config, notesModel) === "model" &&
            config.meeting_notes_provider === recommended.provider &&
            config.meeting_notes_model === recommended.model
          )
            ? recommended.label
            : undefined,
        busy: suggestionBusy,
      }
    : showSuggestion && suggestion
      ? { kind: "upgrade", label: suggestion.label, busy: suggestionBusy }
      : null;

  const dismissSuggestion = () => {
    if (!suggestion || !onCommitConfig) return;
    setSuggestionHidden(true);
    const dismissed = config.dismissed_offer_ids ?? [];
    onCommitConfig({ dismissed_offer_ids: [...dismissed, suggestionDismissId(suggestion)] }).catch((err) => {
      console.error(`[Meetings] notes suggestion dismiss failed error_type=${errorType(err)}`);
    });
  };

  const profileNameRef = useRef(profileName);
  profileNameRef.current = profileName;
  useEffect(
    () =>
      subscribe((event) => {
        if (event.type !== "meeting.notes" || event.meeting_id !== id) return;
        if (event.phase === "drafting") {
          setDrafting(true);
          setProgress(event.progress);
        } else if (event.phase === "ready") {
          terminalFor.current = draftRequest.current;
          setDrafting(false);
          setProgress(null);
          setProblem(null);
          void onRefresh();
          onToast({ message: `Notes drafted with ${profileNameRef.current}` });
        } else {
          terminalFor.current = draftRequest.current;
          setDrafting(false);
          setProgress(null);
          setProblem(notesProblemFor(event.error));
          void onRefresh();
        }
      }),
    [subscribe, id, onRefresh, onToast],
  );

  // ------------------------------------------------------------ notes

  const draft = async (overwrite = false) => {
    setRedraft(null);
    const request = ++draftRequest.current;
    try {
      const outcome = await draftNotes(id, { profile_id: selectedProfileId, ...(overwrite ? { overwrite_edited: true } : {}) });
      if (request !== draftRequest.current) return;
      switch (outcome.kind) {
        case "drafting":
          // The job already finished (or failed) before this 202 arrived.
          if (terminalFor.current >= request) break;
          setDrafting(true);
          setProblem(null);
          if (drafted) onToast({ message: `Redrafting notes with ${profileName}` });
          break;
        case "edited_sections":
          setRedraft(outcome.sections.length ? outcome.sections : ["summary"]);
          break;
        case "cloud_meeting_consent_required":
          setConsent({ provider: outcome.provider, model: outcome.model, lines: outcome.lines });
          break;
        case "needs_customizable_model":
        case "enhancement_unavailable":
        case "notes_model_unavailable":
        case "notes_off":
        case "enhancement_cannot_draft":
        case "insufficient_memory":
        case "no_transcript":
          setProblem(outcome.kind);
          break;
        case "meeting_busy":
          onToast({ message: "Wait until the meeting finishes processing." });
          break;
      }
    } catch (err) {
      console.error(`[Meetings] draft notes failed error_type=${errorType(err)}`);
      if (request === draftRequest.current) setProblem("failed");
    }
  };

  // ------------------------------------------------------------ delete

  const doDeleteAudio = async () => {
    setDeletingAudio(true);
    try {
      await deleteMeetingAudio(id);
      setConfirmDeleteAudio(false);
      await onRefresh();
      onToast({ message: "Audio deleted" });
    } catch (err) {
      console.error(`[Meetings] delete audio failed error_type=${errorType(err)}`);
      setConfirmDeleteAudio(false);
      onToast({
        message:
          err instanceof MeetingApiError && err.code === "meeting_busy"
            ? "This meeting is still processing. Try again when it finishes."
            : "Couldn't delete the audio. Try again.",
      });
    } finally {
      setDeletingAudio(false);
    }
  };

  const doDelete = async () => {
    setDeleting(true);
    onDeleting?.(true);
    try {
      await deleteMeeting(id);
      setConfirmDelete(false);
      onToast({ message: "Meeting deleted" });
      onDeleted();
    } catch (err) {
      onDeleting?.(false);
      console.error(`[Meetings] delete failed error_type=${errorType(err)}`);
      setConfirmDelete(false);
      onToast({
        message:
          err instanceof MeetingApiError && err.code === "meeting_busy"
            ? "This meeting is still processing. Try again when it finishes."
            : "Couldn't delete this meeting. Try again.",
      });
    } finally {
      setDeleting(false);
    }
  };

  const acceptConsent = async () => {
    if (!consent) return;
    setConsentBusy(true);
    try {
      await recordNotesConsent(consent.provider, consent.model);
      setConsent(null);
      await draft(false);
    } catch (err) {
      console.error(`[Meetings] notes consent failed error_type=${errorType(err)}`);
      setConsent(null);
      setProblem("failed");
    } finally {
      setConsentBusy(false);
    }
  };

  const saveSections = async (sections: NotesSection[]) => {
    try {
      await patchMeeting(id, { sections });
      await onRefresh();
    } catch (err) {
      console.error(`[Meetings] sections save failed error_type=${errorType(err)}`);
      onToast({ message: SAVE_FAILED });
    }
  };

  const saveNotes = async (notes: string) => {
    try {
      await patchMeeting(id, { notes });
      await onRefresh();
    } catch (err) {
      console.error(`[Meetings] notes save failed error_type=${errorType(err)}`);
      onToast({ message: SAVE_FAILED });
    }
  };

  // ------------------------------------------------------------ speakers

  const doRename = async (speakerId: string, name: string) => {
    setRename(null);
    const previous = record.speakers.find((s) => s.id === speakerId)?.display_name ?? null;
    try {
      await renameSpeaker(id, speakerId, name);
      const n = turnCount(record.turns, speakerId);
      onToast({
        message: `Renamed to ${name} in ${n} ${n === 1 ? "turn" : "turns"}`,
        undo: () => void renameSpeaker(id, speakerId, previous).then(onRefresh).catch(() => onToast({ message: SAVE_FAILED })),
      });
      await onRefresh();
    } catch (err) {
      console.error(`[Meetings] rename failed error_type=${errorType(err)}`);
      onToast({ message: SAVE_FAILED });
    }
  };

  const doMerge = async (sourceId: string, targetId: string) => {
    setMergeSource(null);
    // Read before the merge: an unnamed target takes the source's name.
    const targetName = mergedLabel(speakers.find((s) => s.id === sourceId), speakers.find((s) => s.id === targetId), names);
    try {
      await mergeSpeakers(id, sourceId, targetId);
      if (only === sourceId) setOnly(targetId);
      onToast({
        message: `Merged into ${targetName}`,
        undo: () => void undoMerge(id, sourceId).then(onRefresh).catch(() => onToast({ message: SAVE_FAILED })),
      });
      await onRefresh();
    } catch (err) {
      console.error(`[Meetings] merge failed error_type=${errorType(err)}`);
      onToast({ message: SAVE_FAILED });
    }
  };

  const doReassign = async (index: number, speakerId: string) => {
    setReassign(null);
    const previous = record.turns[index]?.speaker_id;
    if (!previous || previous === speakerId) return;
    try {
      await reassignTurn(id, index, speakerId);
      onToast({
        message: `Turn moved to ${names[speakerId]}`,
        undo: () => void reassignTurn(id, index, previous).then(onRefresh).catch(() => onToast({ message: SAVE_FAILED })),
      });
      await onRefresh();
    } catch (err) {
      console.error(`[Meetings] reassign failed error_type=${errorType(err)}`);
      onToast({ message: SAVE_FAILED });
    }
  };

  const fallbackName = (speakerId: string) => names[speakerId] ?? `Speaker ${speakerId.replace(/\D/g, "")}`;

  /** Move a range of a turn's words (or, with ``whole``, the whole turn) to a
   *  speaker; null makes a new one. Undo sends the moved range back. */
  const doAssignWords = async (index: number, range: [number, number], speakerId: string | null, whole = false, newName?: string) => {
    setReassign(null);
    setEdit(null);
    setPill(null);
    window.getSelection?.()?.removeAllRanges();
    const turn = record.turns[index];
    if (!turn || turn.speaker_id === speakerId) return;
    try {
      const result = await assignWords(id, index, range[0], range[1], speakerId);
      const count = range[1] - range[0] + 1;
      const named = speakerId === null && newName ? await nameNewSpeaker(result.speaker_id, newName) : false;
      const name = named ? newName! : fallbackName(result.speaker_id);
      onToast({
        message: whole ? `Turn moved to ${name}` : `${count} ${count === 1 ? "word" : "words"} moved to ${name}`,
        undo: () =>
          void assignWords(id, result.turn_index, result.first_word, result.last_word, result.previous_speaker_id)
            .then(onRefresh)
            .catch(() => onToast({ message: SAVE_FAILED })),
      });
      await onRefresh();
      setFlash(result.turn_index);
      setTimeout(() => setFlash((f) => (f === result.turn_index ? null : f)), 1400);
    } catch (err) {
      console.error(`[Meetings] assign words failed error_type=${errorType(err)}`);
      onToast({ message: SAVE_FAILED });
    }
  };

  /** Name a speaker just created from New speaker. The move already landed,
   *  so a failed rename leaves it unnamed with an error, not undone. */
  const nameNewSpeaker = async (speakerId: string, name: string) => {
    try {
      await renameSpeaker(id, speakerId, name);
      return true;
    } catch (err) {
      console.error(`[Meetings] name new speaker failed error_type=${errorType(err)}`);
      onToast({ message: SAVE_FAILED });
      return false;
    }
  };

  const pickSpeaker = (speakerId: string | null, newName?: string) => {
    if (!reassign) return;
    const turn = record.turns[reassign.index];
    if (!turn) return;
    if (reassign.split) return void doEditSplit(reassign.index, reassign.split, speakerId, newName);
    if (reassign.range) return void doAssignWords(reassign.index, reassign.range, speakerId, false, newName);
    if (speakerId === null) return void doAssignWords(reassign.index, [0, turn.words.length - 1], null, true, newName);
    void doReassign(reassign.index, speakerId);
  };

  /** Save a turn's edited text. Undo puts the exact original words back.
   *  Edit mode stays open (with the draft) until the save lands. */
  const doEditText = async (index: number, text: string) => {
    const turn = record.turns[index];
    if (!turn || edit?.saving) return;
    if (!text.trim()) {
      setEdit((e) => (e ? { ...e, error: EMPTY_TURN_ERROR } : e));
      return;
    }
    if (text.split(/\s+/).filter(Boolean).join(" ") === turnText(turn)) {
      setEdit(null);
      return;
    }
    setEdit((e) => (e ? { ...e, saving: true, error: null } : e));
    try {
      const result = await editTurn(id, index, text);
      setEdit(null);
      onToast({
        message: "Text updated",
        undo: () => void undoEditTurn(id, result).then(onRefresh).catch(() => onToast({ message: SAVE_FAILED })),
      });
      await onRefresh();
    } catch (err) {
      console.error(`[Meetings] edit turn failed error_type=${errorType(err)}`);
      setEdit((e) => (e ? { ...e, saving: false } : e));
      onToast({ message: SAVE_FAILED });
    }
  };

  /** Save the edited text and give the words at the split to a speaker (null
   *  makes a new one), in one step with one Undo. */
  const doEditSplit = async (
    index: number,
    split: { text: string; start: number; end: number },
    speakerId: string | null,
    newName?: string,
  ) => {
    setReassign(null);
    const turn = record.turns[index];
    if (!turn) return;
    // Picking the turn's own speaker splits nothing; the text still saves.
    if (turn.speaker_id === speakerId) return void doEditText(index, split.text);
    setEdit((e) => (e ? { ...e, saving: true, error: null } : e));
    try {
      const result = await editTurn(id, index, split.text, { start: split.start, end: split.end, speakerId });
      setEdit(null);
      const moved = result.split;
      const named = moved && speakerId === null && newName ? await nameNewSpeaker(moved.speaker_id, newName) : false;
      if (moved) {
        onToast({
          message: `${moved.count} ${moved.count === 1 ? "word" : "words"} moved to ${named ? newName : fallbackName(moved.speaker_id)}`,
          undo: () => void undoEditTurn(id, result).then(onRefresh).catch(() => onToast({ message: SAVE_FAILED })),
        });
      }
      await onRefresh();
      if (moved) {
        setFlash(moved.turn_index);
        setTimeout(() => setFlash((f) => (f === moved.turn_index ? null : f)), 1400);
      }
    } catch (err) {
      console.error(`[Meetings] split turn failed error_type=${errorType(err)}`);
      setEdit((e) => (e ? { ...e, saving: false } : e));
      onToast({ message: SAVE_FAILED });
    }
  };

  /** Split from Edit mode: the speaker menu opens at the Split button for the
   *  words the cursor or selection marks. */
  const editSplit = (text: string, start: number, end: number, anchor: HTMLElement) => {
    if (!edit) return;
    if (!text.trim()) return void setEdit({ ...edit, error: EMPTY_TURN_ERROR });
    const span = splitSpan(text, start, end);
    if (!span) return;
    setReassign({ index: edit.index, anchor, split: { text, start, end, count: span.count } });
  };

  // Esc leaves Edit mode (an open field or the menu handles Esc first).
  useEffect(() => {
    if (!edit) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !reassign && !edit.saving) setEdit(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [edit, reassign]);

  // Past names for the name field: the preloaded recent ones for an empty
  // field, otherwise the backend's ranked matches. Names already in this
  // meeting are left out.
  const suggestNames = useCallback(
    async (query: string) => {
      const inMeeting = new Set(Object.values(names).map((n) => n.trim().toLowerCase()));
      const list = query ? await speakerSuggestions(id, query) : nameSuggestions;
      return list.filter((n) => !inMeeting.has(n.trim().toLowerCase())).slice(0, 4);
    },
    [id, nameSuggestions, names],
  );

  // Past names for the inline rename, loaded once per meeting.
  useEffect(() => {
    let cancelled = false;
    speakerSuggestions(id, "")
      .then((list) => {
        if (!cancelled) setNameSuggestions(list);
      })
      .catch(() => {
        /* Suggestions are optional. */
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  // The pill goes when the selection does.
  useEffect(() => {
    if (!pill || reassign) return;
    const clear = () => {
      const sel = window.getSelection?.();
      if (!sel || sel.isCollapsed) setPill(null);
    };
    document.addEventListener("selectionchange", clear);
    window.addEventListener("scroll", clear, true);
    return () => {
      document.removeEventListener("selectionchange", clear);
      window.removeEventListener("scroll", clear, true);
    };
  }, [pill, reassign]);

  // Leaving the transcript or the meeting becoming busy ends Edit mode.
  useEffect(() => {
    if (busy || view !== "transcript") {
      setEdit(null);
      setPill(null);
    }
  }, [busy, view]);

  const playFrom = (seconds: number) => {
    setView("transcript");
    setSeek({ seconds, nonce: Date.now(), play: true });
  };

  const playSample = (speakerId: string) => {
    setRename(null);
    const own = record.turns.filter((t) => t.speaker_id === speakerId);
    if (!own.length) return;
    const longest = own.reduce((a, b) => (b.end - b.start > a.end - a.start ? b : a));
    playFrom(longest.start);
  };

  const toggleFilter = (speakerId: string, anchor: HTMLElement) => {
    setRename(null);
    setOnly(shownOnly === speakerId ? null : speakerId);
    anchor.focus();
  };

  // ------------------------------------------------------------ jump

  const jumpTo = (seconds: number) => {
    pendingJump.current = turnIndexAt(record.turns, seconds);
    setOnly(null);
    setView("transcript");
    setSeek({ seconds, nonce: Date.now(), play: false });
  };
  useEffect(() => {
    if (view !== "transcript" || pendingJump.current == null) return;
    const idx = pendingJump.current;
    pendingJump.current = null;
    const row = document.querySelector<HTMLElement>(`[data-turn-index="${idx}"]`);
    row?.scrollIntoView?.({ block: "center" });
    setFlash(idx);
    const t = setTimeout(() => setFlash(null), 1400);
    return () => clearTimeout(t);
  }, [view]);

  // ------------------------------------------------------------ copy/export

  const copyNotes = async () => {
    try {
      await copyRich(notesHtml(record, names), notesMarkdown(record, names));
      onToast({ message: "Notes copied" });
    } catch (err) {
      console.error(`[Meetings] copy notes failed error_type=${errorType(err)}`);
    }
  };
  const copyTranscript = async () => {
    try {
      await navigator.clipboard.writeText(transcriptPlainText(record, names));
      onToast({ message: "Transcript copied with speaker names and timestamps" });
    } catch (err) {
      console.error(`[Meetings] copy transcript failed error_type=${errorType(err)}`);
    }
  };
  const copyAiPrompt = async () => {
    const style = config.profiles?.find((p) => p.id === selectedProfileId)?.prompt;
    try {
      await navigator.clipboard.writeText(aiNotesPrompt(record, names, style));
      // Your notes' editor opens with what to do next.
      return true;
    } catch (err) {
      console.error(`[Meetings] copy prompt failed error_type=${errorType(err)}`);
      onToast({ message: "Couldn't copy the prompt. Try again." });
      return false;
    }
  };
  const copyTurn = async (index: number) => {
    const t = record.turns[index];
    if (!t) return;
    try {
      await navigator.clipboard.writeText(`${names[t.speaker_id]} [${formatClock(t.start)}]\n${turnText(t)}\n`);
      onToast({ message: "Turn copied" });
    } catch (err) {
      console.error(`[Meetings] copy turn failed error_type=${errorType(err)}`);
    }
  };
  const exportFile = async (kind: "markdown" | "audio") => {
    setExportOpen(false);
    try {
      const blob = await fetchMeetingFile(kind === "markdown" ? meetingExportUrl(id) : meetingAudioUrl(id, true));
      const result = await saveBlob(blob, `${fileStem(record)}.${kind === "markdown" ? "md" : "wav"}`, kind === "markdown" ? "md" : "wav");
      if (result === "saved") onToast({ message: kind === "markdown" ? "Markdown file saved" : "Audio saved" });
    } catch (err) {
      console.error(`[Meetings] export failed kind=${kind} error_type=${errorType(err)}`);
      onToast({ message: "Couldn't export this meeting. Try again." });
    }
  };

  // ------------------------------------------------------------ render

  const durationS = (record.duration_ms ?? 0) / 1000 || (record.turns[record.turns.length - 1]?.end ?? 0);
  const peaks = useMemo(() => turnPeaks(record.turns, durationS), [record, durationS]);
  const barColor = useCallback(
    (f: number) => {
      const who = speakerAt(record.turns, f * durationS);
      if (shownOnly && who !== shownOnly) return "color-mix(in srgb, var(--color-steel) 22%, transparent)";
      return who ? `var(--spk-${tints[who] ?? 1})` : "var(--color-frost)";
    },
    [record, durationS, tints, shownOnly],
  );
  const onlySegments = useMemo(
    () => (shownOnly ? record.turns.filter((t) => t.speaker_id === shownOnly).map((t) => ({ start: t.start, end: t.end })) : null),
    [record, shownOnly],
  );
  const renameRow = rename ? speakers.find((s) => s.id === rename.id) : undefined;
  const mergeRow = mergeSource ? speakers.find((s) => s.id === mergeSource) : undefined;

  return (
    <div className="space-y-4">
      <div>
        <div className="mb-2.5">
          <BackLink onClick={onBack} />
        </div>
        <div className="flex items-start justify-between gap-3">
          <div className="min-w-0">
            <EditableTitle meetingId={id} title={record.title} size="page" onSaved={() => void onRefresh()} onError={() => onToast({ message: SAVE_FAILED })} />
            <div className="text-[11px] mt-[3px]" style={{ color: "color-mix(in srgb, var(--color-steel) 75%, transparent)" }}>
              {formatMeetingWhen(record.created_at)}
              {record.duration_ms != null && ` · ${formatMeetingLength(record.duration_ms)}`}
              {!noSpeech && ` · ${speakers.length} ${speakers.length === 1 ? "speaker" : "speakers"}`}
            </div>
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            <PrimaryButton onClick={() => void copyNotes()} disabled={!drafted && !record.notes.trim()} className="inline-flex items-center gap-1.5 h-7 px-2.5 text-[12px]">
              <CopyGlyph size={13} />
              Copy notes
            </PrimaryButton>
            <SecondaryButton type="button" onClick={() => void copyTranscript()} disabled={noSpeech} className={`${smallButton} disabled:opacity-50`}>
              Copy transcript
            </SecondaryButton>
            <ExportButton open={exportOpen} setOpen={setExportOpen} hasAudio={record.has_audio} onExport={(k) => void exportFile(k)} />
            <HoverTooltip content="Delete meeting" side="bottom-right">
              <SecondaryButton
                type="button"
                aria-label="Delete meeting"
                onClick={() => setConfirmDelete(true)}
                disabled={busy}
                className="w-7 h-7 rounded-full inline-flex items-center justify-center text-steel hover:text-rose disabled:opacity-50"
              >
                <TrashGlyph size={14} />
              </SecondaryButton>
            </HoverTooltip>
          </div>
        </div>
        <div
          role="tablist"
          aria-label="Meeting view"
          className="inline-flex p-[3px] gap-0.5 rounded-full mt-3.5"
          style={{ background: "var(--surface-control)", border: "1px solid var(--border-hairline-steel)" }}
        >
          {(["notes", "transcript"] as const).map((v) => (
            <button
              key={v}
              type="button"
              role="tab"
              aria-selected={view === v}
              onClick={() => setView(v)}
              className={`h-[26px] px-3 rounded-full text-[12px] font-medium cursor-pointer ${view === v ? "text-white" : "text-steel hover:text-slate"}`}
              style={view === v ? { background: "var(--accent-fill)" } : undefined}
            >
              {v === "notes" ? "Notes" : "Transcript"}
            </button>
          ))}
        </div>
      </div>

      {record.state === "failed" && <Banner tone="err">{failureText(record.failure_reason)}</Banner>}

      {view === "notes" ? (
        <NotesView
          record={record}
          names={names}
          tints={tints}
          profiles={profiles}
          selectedProfileId={selectedProfileId}
          onSelectProfile={setSelectedProfileId}
          drafting={drafting}
          noSpeech={noSpeech}
          progress={progress}
          problem={problem}
          onDraft={() => void draft(false)}
          onSaveSections={(s) => void saveSections(s)}
          onSaveNotes={(n) => void saveNotes(n)}
          onJump={jumpTo}
          onManageProfiles={() => onNavigate("enhancement")}
          onEditStyle={editor ? setEditingProfileId : undefined}
          notesModel={
            onCommitConfig
              ? {
                  config,
                  info: notesModel,
                  onSelect: (mode) => void selectNotesMode(mode),
                  onChangeModel: () => void changeNotesModel(),
                }
              : undefined
          }
          draftingOff={notesMode(config, notesModel) === "off"}
          onOpenSettings={onOpenSettings}
          suggestion={notesBanner}
          onUseSuggestion={() => void (notesBanner?.kind === "gemma" ? applyRecommended() : acceptSuggestion())}
          onDismissSuggestion={notesBanner?.kind === "gemma" ? dismissGemmaWarning : dismissSuggestion}
          onCopyPrompt={noSpeech || !record.turns.length ? undefined : copyAiPrompt}
        />
      ) : noSpeech ? (
        <NoSpeechCard onOpenSettings={onOpenSettings} />
      ) : (
        <>
          <SpeakerRow
            speakers={speakers.map((s) => ({ id: s.id, name: names[s.id], tint: tints[s.id] ?? 1, unnamed: !s.display_name }))}
            only={shownOnly}
            openId={rename?.id ?? null}
            onOpenCard={(speakerId, anchor) => setRename({ id: speakerId, anchor })}
          />

          {shownOnly && (
            <SpeakerFilterPill
              className="sticky top-3 z-10"
              name={names[shownOnly]}
              tint={tints[shownOnly] ?? 1}
              shown={turnCount(record.turns, shownOnly)}
              total={record.turns.length}
              onClear={() => setOnly(null)}
            />
          )}

          {record.has_audio && (
            <WaveformPlayer
              peaks={peaks}
              loadAudioUrl={loadAudioUrl}
              durationMs={record.duration_ms ?? durationS * 1000}
              barColor={barColor}
              seekRequest={seek}
              segments={onlySegments}
              actions={
                <HoverTooltip content="Delete audio" side="bottom-right">
                  <SecondaryButton
                    type="button"
                    aria-label="Delete audio"
                    onClick={() => setConfirmDeleteAudio(true)}
                    disabled={busy}
                    className="shrink-0 w-7 h-7 rounded-full inline-flex items-center justify-center text-steel hover:text-rose disabled:opacity-50"
                  >
                    <TrashGlyph size={14} />
                  </SecondaryButton>
                </HoverTooltip>
              }
            />
          )}

          {!record.has_audio && (record.state === "ready" || record.state === "failed") && (
            <div className="flex items-center gap-2 rounded-[18px] border border-dashed border-[var(--border-hairline-steel)] px-3.5 py-2.5 text-[12px] text-steel">
              <TrashGlyph size={12} />
              Audio deleted. The transcript and notes are still here.
            </div>
          )}

          <TranscriptTurns
            turns={record.turns}
            names={names}
            tints={tints}
            flashIndex={flash}
            only={shownOnly}
            onNameClick={(speakerId, anchor) => setRename({ id: speakerId, anchor })}
            actions={{
              onPlay: (i) => playFrom(record.turns[i].start),
              onReassign: (i, anchor) => setReassign({ index: i, anchor }),
              onCopy: (i) => void copyTurn(i),
              onEdit: (i) => {
                setReassign(null);
                setPill(null);
                window.getSelection?.()?.removeAllRanges();
                setEdit({ index: i });
              },
              onEditSave: (text) => {
                if (edit) void doEditText(edit.index, text);
              },
              onEditCancel: () => {
                setReassign(null);
                setEdit(null);
              },
              onEditChange: () => setEdit((e) => (e?.error ? { ...e, error: null } : e)),
              onEditSplit: editSplit,
              onEditSplitAnchor: (anchor) => setReassign((r) => (r?.split ? { ...r, anchor } : r)),
              onSelectWords: (i, first, last, rect) => setPill({ index: i, range: [first, last], rect }),
              edit: edit && {
                ...edit,
                pending: reassign?.split && reassign.index === edit.index ? reassign.split : null,
              },
              reassignDisabled: busy,
              openIndex: reassign?.index ?? null,
            }}
          />
        </>
      )}

      {rename && renameRow && (
        <SpeakerCard
          anchor={rename.anchor}
          meetingId={id}
          label={names[rename.id]}
          currentName={renameRow.display_name ?? ""}
          tint={tints[rename.id] ?? 1}
          live={false}
          turns={turnCount(record.turns, rename.id)}
          share={shares[rename.id] ?? 0}
          source={mic.has(rename.id) ? "mic" : "computer"}
          usedNames={speakers.map((s) => names[s.id])}
          busy={busy}
          onRename={(name) => void doRename(rename.id, name)}
          onClose={() => setRename(null)}
          filtered={shownOnly === rename.id}
          onToggleFilter={() => toggleFilter(rename.id, rename.anchor)}
          onMerge={
            speakers.length > 1
              ? () => {
                  setMergeSource(rename.id);
                  setRename(null);
                }
              : undefined
          }
          onPlaySample={record.has_audio ? () => playSample(rename.id) : undefined}
        />
      )}

      {pill && !busy && !edit && (
        <button
          type="button"
          data-testid="selection-change-speaker"
          onMouseDown={(e) => e.preventDefault()}
          onClick={(e) => setReassign({ index: pill.index, anchor: e.currentTarget, range: pill.range })}
          className="fixed z-40 inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[12px] text-slate cursor-pointer"
          style={{ ...popSurface, left: pill.rect.left, top: Math.max(8, pill.rect.top - 34) }}
        >
          <SwapGlyph size={12} />
          {ASSIGN_SPEAKER}
        </button>
      )}

      {reassign && !busy && (
        <ReassignMenu
          anchor={reassign.anchor}
          align="left"
          current={record.turns[reassign.index]?.speaker_id ?? ""}
          wordCount={reassign.split ? reassign.split.count : reassign.range ? reassign.range[1] - reassign.range[0] + 1 : null}
          speakers={speakers.map((s) => s.id)}
          names={names}
          tints={tints}
          rename={{
            current: Object.fromEntries(record.speakers.map((s) => [s.id, s.display_name ?? ""])),
            suggest: suggestNames,
            onSave: (speakerId, name) => void doRename(speakerId, name),
          }}
          onPick={pickSpeaker}
          onClose={() => {
            setReassign(null);
            setPill(null);
          }}
        />
      )}

      {mergeRow && !busy && (
        <MergeSpeakersDialog
          source={mergeRow}
          speakers={speakers}
          names={names}
          initialTarget={speakers.find((s) => s.id !== mergeRow.id)?.id ?? ""}
          turns={turnCount(record.turns, mergeRow.id)}
          onMerge={(target) => void doMerge(mergeRow.id, target)}
          onCancel={() => setMergeSource(null)}
        />
      )}

      {confirmDelete && (
        <DeleteMeetingDialog busy={deleting} onConfirm={() => void doDelete()} onCancel={() => setConfirmDelete(false)} />
      )}

      {confirmDeleteAudio && (
        <DeleteAudioDialog busy={deletingAudio} onConfirm={() => void doDeleteAudio()} onCancel={() => setConfirmDeleteAudio(false)} />
      )}

      {redraft && (
        <RedraftConfirmDialog sections={redraft} profileName={profileName} onConfirm={() => void draft(true)} onCancel={() => setRedraft(null)} />
      )}

      {editor && editingProfileId && (
        <NotesProfileEditor
          profileId={editingProfileId}
          onClose={() => {
            setEditingProfileId(null);
            void loadProfiles();
          }}
          config={config}
          onConfigChange={editor.onConfigChange}
          subscribe={subscribe}
          send={editor.send}
          connected={editor.connected}
          advancedCapabilities={editor.advancedCapabilities ?? null}
        />
      )}

      {notesFlow.elements}
      {consent && (
        <NotesConsentDialog
          provider={providerLabel(consent.provider)}
          lines={consent.lines}
          busy={consentBusy}
          onAccept={() => void acceptConsent()}
          onCancel={() => setConsent(null)}
        />
      )}
    </div>
  );
}

function ExportButton({
  open,
  setOpen,
  hasAudio,
  onExport,
}: {
  open: boolean;
  setOpen: (open: boolean) => void;
  hasAudio: boolean;
  onExport: (kind: "markdown" | "audio") => void;
}) {
  const anchorRef = useRef<HTMLSpanElement>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  useDismiss(open, [anchorRef, panelRef], () => setOpen(false));
  return (
    <>
      <span ref={anchorRef} className="inline-flex">
        <SecondaryButton type="button" aria-haspopup="menu" aria-expanded={open} onClick={() => setOpen(!open)} className={smallButton}>
          <ExportGlyph size={14} />
          Export
        </SecondaryButton>
      </span>
      {open && (
        <AnchoredPopover anchorRef={anchorRef} align="right" width={262} gap={6}>
          <div ref={panelRef} role="menu" aria-label="Export" className="p-2" style={popSurface}>
            <div className="text-[13px] font-medium text-slate px-2 pt-1 pb-1.5">Export</div>
            <MenuItem onClick={() => onExport("markdown")}>
              <span className="text-steel"><NoteGlyph size={13} /></span>
              <span>
                Markdown file
                <span className="block text-[11px] text-steel mt-px">Notes and the full transcript (.md)</span>
              </span>
            </MenuItem>
            <MenuItem onClick={() => onExport("audio")} disabled={!hasAudio}>
              <span className="text-steel"><WaveGlyph size={13} /></span>
              <span>
                Save audio
                <span className="block text-[11px] text-steel mt-px">WAV (.wav)</span>
              </span>
            </MenuItem>
            <p className="text-[11px] text-steel leading-normal px-2 pt-1 pb-0.5">
              Exported files are saved unencrypted and aren't deleted with your transcripts.
            </p>
          </div>
        </AnchoredPopover>
      )}
    </>
  );
}

export function menuSubtitle(wordCount: number | null): string {
  // Reads on from the title: "Assign speaker / To this turn only".
  if (wordCount == null) return "To this turn only";
  return wordCount === 1 ? "To 1 highlighted word" : `To ${wordCount} highlighted words`;
}

function ReassignMenu({
  anchor,
  align = "right",
  current,
  wordCount,
  speakers,
  names,
  tints,
  rename,
  onPick,
  onClose,
}: {
  anchor: HTMLElement;
  align?: "left" | "right";
  current: string;
  /** Words this changes; null for the whole turn. */
  wordCount: number | null;
  speakers: string[];
  names: Record<string, string>;
  tints: Record<string, number>;
  /** Rename a speaker from the pencil on its row (shown on hover or focus). */
  rename?: { current: Record<string, string>; suggest: (query: string) => Promise<string[]>; onSave: (speakerId: string, name: string) => void };
  /** A speaker id, or null for a new speaker with an optional name. */
  onPick: (speakerId: string | null, name?: string) => void;
  onClose: () => void;
}) {
  const anchorRef = useMemo(() => ({ current: anchor }), [anchor]);
  const panelRef = useRef<HTMLDivElement>(null);
  useDismiss(true, [anchorRef, panelRef], onClose);
  const [renaming, setRenaming] = useState<string | null>(null);
  const [naming, setNaming] = useState(false);
  return (
    // keepTop: a row turning into a name field never moves the rows around it.
    <AnchoredPopover anchorRef={anchorRef} align={align} width={240} gap={6} keepTop>
      <div ref={panelRef} role="menu" aria-label={ASSIGN_SPEAKER} aria-describedby="reassign-menu-subtitle" className="p-2" style={popSurface}>
        <div className="text-[13px] font-medium text-slate px-2 pt-1">{ASSIGN_SPEAKER}</div>
        <div id="reassign-menu-subtitle" className="text-[11px] text-steel px-2 pb-1.5">{menuSubtitle(wordCount)}</div>
        {speakers.map((sid) =>
          renaming === sid && rename ? (
            // Renaming keeps the row: its dot and height stay, the name becomes a field.
            <div key={sid} className="flex items-start gap-2 px-2 py-1" style={spkVar(tints[sid] ?? 1)}>
              <span className="h-6 flex items-center"><SpeakerDot /></span>
              <RenameField
                name={names[sid]}
                current={rename.current[sid] ?? ""}
                suggest={rename.suggest}
                onSave={(value) => {
                  setRenaming(null);
                  rename.onSave(sid, value);
                }}
                onCancel={() => setRenaming(null)}
              />
            </div>
          ) : (
            <div key={sid} className="group/row relative" data-testid="speaker-menu-row">
              <MenuItem role="menuitemradio" selected={sid === current} onClick={() => onPick(sid)} style={spkVar(tints[sid] ?? 1)}>
                <SpeakerDot />
                <span className="min-w-0 truncate">{names[sid]}</span>
                {sid === current && <span className={`ml-auto text-[11px] text-steel ${rename ? "mr-6" : ""}`}>Current</span>}
              </MenuItem>
              {rename && (
                // Out of the row's flow, so rows keep the menu's spacing; shown
                // while the row is hovered or the pencil has keyboard focus.
                <span className="absolute right-1 top-1/2 -translate-y-1/2 flex opacity-0 group-hover/row:opacity-100 focus-within:opacity-100 transition-opacity">
                  <HoverTooltip content={`Rename ${names[sid]}`} side="auto" width="w-max">
                    <button
                      type="button"
                      aria-label={`Rename ${names[sid]}`}
                      onClick={() => setRenaming(sid)}
                      className="w-6 h-6 rounded-full inline-flex items-center justify-center text-steel cursor-pointer hover:bg-[var(--surface-hover)] hover:text-slate"
                    >
                      <PencilGlyph size={13} />
                    </button>
                  </HoverTooltip>
                </span>
              )}
            </div>
          ),
        )}
        <div className="my-1 mx-2 h-px bg-[var(--border-hairline-steel)]" />
        {naming ? (
          // New speaker becomes a name field in place; Enter or Add confirms,
          // with or without a name, and Esc returns to the menu.
          <div className="flex items-start gap-2 px-2 py-1">
            <span aria-hidden className="h-6 w-2 flex items-center justify-center text-steel">+</span>
            <RenameField
              newSpeaker
              name=""
              current=""
              suggest={rename?.suggest}
              onSave={(value) => {
                setNaming(false);
                onPick(null, value || undefined);
              }}
              onCancel={() => setNaming(false)}
            />
          </div>
        ) : (
          <MenuItem onClick={() => (rename ? setNaming(true) : onPick(null))}>
            <span aria-hidden className="w-2 text-center text-steel">+</span>
            New speaker
          </MenuItem>
        )}
      </div>
    </AnchoredPopover>
  );
}
