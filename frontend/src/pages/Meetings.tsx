import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { RecoverySetupGate } from "../components/RecoverySetupGate";
import { RecoveryUnlockScreen } from "../components/RecoveryUnlockScreen";
import type { AppConfig } from "../lib/api/config";
import {
  computerAudioPermissionAction,
  endMeeting,
  getMeeting,
  getNotesProfiles,
  MeetingApiError,
  recordNotesConsent,
  startMeeting,
  type MeetingRecord,
  type NotesModelInfo,
  type NotesProfile,
} from "../lib/api/meetings";
import type { AdvancedCapabilityReport } from "../lib/advancedCapabilities";
import type { DailyUseCapabilityReport } from "../lib/dailyUseCapabilities";
import { historyPlatform } from "../lib/historyRecoveryCopy";
import { errorType } from "../lib/logCapture";
import type { AppEvent } from "../lib/socket/events";
import type { HistoryRecoveryHandle } from "../lib/useHistoryRecovery";
import type { LockStatus } from "../lib/useLockdown";
import { LiveMeeting } from "./meetings/LiveMeeting";
import { MeetingDetail, type MeetingDetailProps } from "./meetings/MeetingDetail";
import { MeetingSettings } from "./meetings/MeetingSettings";
import { MeetingSetup } from "./meetings/MeetingSetup";
import { MeetingsList } from "./meetings/MeetingsList";
import { NotesConsentDialog } from "./meetings/MeetingDialogs";
import { cloudModelLabel, providerShortName, useNotesModelFlow, type NotesTarget } from "./meetings/notesModel";
import { meetingTitle } from "./meetings/meetingFormat";
import { ProcessingView } from "./meetings/ProcessingView";
import { StartMeetingDialog, type StartMeetingChoice } from "./meetings/StartMeetingDialog";
import { MeetingToast, type ToastState } from "./meetings/ui";
import { usesOpaqueInputIdentity } from "../lib/inputDeviceSelection";

/** The microphone's name for the meeting views. Windows stores the device
 *  name itself; Mac stores an opaque id with a saved label. */
function meetingMicLabel(config: AppConfig): string {
  if (!config.audio_input_device) return "System default microphone";
  if (!usesOpaqueInputIdentity(config.audio_input_device_selection_mode)) return config.audio_input_device;
  return config.audio_input_device_label?.trim() || "Saved microphone";
}
import { useElapsed, type MeetingStateHandle } from "./meetings/useMeetingState";

// Meetings tab: list, live view, speaker pass, finished meeting and the
// Meeting settings seam. Gated like Transcripts (Lockdown lock, missing key,
// recovery setup). Meeting content is never logged.

export type MeetingsView = { view: "list" } | { view: "meeting"; id: string } | { view: "settings" };

export type MeetingsNavTarget = "enhancement" | "transcripts" | "controls";

interface MeetingsProps {
  config: AppConfig;
  onConfigChange: (patch: Partial<AppConfig>) => void;
  /** Awaited config write, used before starting a meeting so the backend reads it. */
  onCommitConfig: (patch: Partial<AppConfig>) => Promise<void>;
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  /** Socket send and connection, for the meeting shortcut capture in settings. */
  send: (msg: Record<string, unknown>) => boolean;
  connected: boolean;
  meeting: MeetingStateHandle;
  lockStatus?: LockStatus;
  capabilities?: DailyUseCapabilityReport | null;
  recovery?: HistoryRecoveryHandle;
  onNavigate: (tab: MeetingsNavTarget) => void;
  /** Open Transcripts' required recovery setup. */
  onOpenRecoverySetup: () => void;
  /** Deep link into a view (tray, spotlight, meeting indicator); bumped
   *  `nonce` re-applies it. `start` also opens the Start dialog. */
  request?: { view: MeetingsView; nonce: number; start?: boolean; notesModel?: NotesTarget } | null;
  /** App and site routing capabilities, for the notes profile editor. */
  advancedCapabilities?: AdvancedCapabilityReport | null;
}

function startErrorText(err: unknown): string {
  const code = err instanceof MeetingApiError ? err.code : null;
  switch (code) {
    case "already_recording":
      return "A meeting is already recording.";
    case "no_capture_source":
      return "Turn on the microphone or computer audio to record.";
    case "microphone_unavailable":
      return "Couldn't open your microphone. Check that it's connected, then try again.";
    case "history_unavailable":
      return "Meetings can't be saved right now. Check that saving is on in Transcripts, then try again.";
    default:
      return "Couldn't start the meeting. Try again.";
  }
}

export function Meetings({
  config,
  onConfigChange,
  onCommitConfig,
  subscribe,
  send,
  connected,
  meeting,
  lockStatus,
  capabilities,
  recovery,
  onNavigate,
  onOpenRecoverySetup,
  request,
  advancedCapabilities = null,
}: MeetingsProps) {
  const state = meeting.state;
  const elapsed = useElapsed(meeting);
  // A deep link present at mount opens its view directly (no list flash).
  const [view, setView] = useState<MeetingsView>(() => request?.view ?? { view: "list" });
  const [startOpen, setStartOpen] = useState(false);
  const [starting, setStarting] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  /** The meeting-notes notice at Start, over the Start dialog. */
  const [startNotice, setStartNotice] = useState<{
    choice: StartMeetingChoice;
    provider: string;
    model: string;
    lines: string[];
  } | null>(null);
  const [toast, setToast] = useState<ToastState | null>(null);
  const [recordingTitle, setRecordingTitle] = useState("");

  useEffect(() => {
    if (!request) return;
    setView(request.view);
    if (request.start) setStartOpen(true);
  }, [request]);

  const showToast = useCallback((t: Omit<ToastState, "id">) => setToast({ ...t, id: Date.now() + Math.random() }), []);
  const dismissToast = useCallback(() => setToast(null), []);

  // A requested notes model (the Helium spotlight): only the notes fields
  // change, through the same consent path as Change model.
  const [switchInfo, setSwitchInfo] = useState<NotesModelInfo | null>(null);
  const [pendingSwitch, setPendingSwitch] = useState<NotesTarget | null>(null);
  const handledSwitch = useRef(0);
  const switchFlow = useNotesModelFlow({
    config,
    info: switchInfo,
    commit: onCommitConfig,
    onInfo: (res) => setSwitchInfo(res.notes_model ?? null),
  });
  const switchFlowRef = useRef(switchFlow);
  switchFlowRef.current = switchFlow;
  useEffect(() => {
    const target = request?.notesModel;
    if (!request || !target || handledSwitch.current === request.nonce) return;
    handledSwitch.current = request.nonce;
    getNotesProfiles()
      .then((res) => {
        setSwitchInfo(res.notes_model ?? null);
        setPendingSwitch(target);
      })
      .catch((err) => {
        console.error(`[Meetings] notes model switch failed error_type=${errorType(err)}`);
        showToast({ message: "Couldn't switch to Helium. Choose it in Meeting settings." });
      });
  }, [request, showToast]);
  useEffect(() => {
    if (!pendingSwitch || !switchInfo) return;
    const target = pendingSwitch;
    setPendingSwitch(null);
    void switchFlowRef.current.useTarget(target).then((saved) => {
      if (saved) showToast({ message: `Notes model set to ${cloudModelLabel(switchInfo, target.provider, target.model)}` });
    });
  }, [pendingSwitch, switchInfo, showToast]);

  // The recording meeting's title for the list banner.
  const recordingId = state?.phase === "recording" ? state.meeting_id : null;
  useEffect(() => {
    if (!recordingId) return;
    let cancelled = false;
    const load = () =>
      getMeeting(recordingId)
        .then((r) => {
          if (!cancelled) setRecordingTitle(meetingTitle(r));
        })
        .catch(() => undefined);
    void load();
    const off = subscribe((e) => {
      if (e.type === "meetings.changed" && e.meeting_id === recordingId) void load();
    });
    return () => {
      cancelled = true;
      off();
    };
  }, [recordingId, subscribe]);

  const platform = historyPlatform(capabilities?.platform);
  const lockdownOn = (config.lockdown_mode ?? false) || (lockStatus?.enabled ?? false);
  const historyPolicyOff = lockStatus?.historyDisabled === true;
  const recoveryStatus = recovery?.status;
  const isLocked = lockStatus?.locked ?? false;
  const keyMissing = !lockdownOn && (recoveryStatus?.key_missing === true || recoveryStatus?.key_mismatch === true);
  const needsSetup = !lockdownOn && !keyMissing && !historyPolicyOff && recoveryStatus?.needs_setup === true;

  // Start: save the capture choices, then, when notes would go to a cloud
  // model without the meeting-notes consent, ask first (after the one-time
  // recording reminder in the Start dialog). Declining still starts the
  // meeting, with no automatic draft for it.
  const handleStart = async (choice: StartMeetingChoice, computerUnavailable: boolean) => {
    setStarting(true);
    setStartError(null);
    try {
      const patch: Partial<AppConfig> = {};
      if ((config.meeting_capture_mic ?? true) !== choice.mic) patch.meeting_capture_mic = choice.mic;
      if (!computerUnavailable && (config.meeting_capture_computer ?? true) !== choice.computer) {
        patch.meeting_capture_computer = choice.computer;
      }
      // The toggle is the audio retention picker's on/off: off is "Until
      // processed"; on keeps the chosen window (Forever after Delete after processing).
      if ((config.meeting_keep_audio ?? true) !== choice.keepAudio) {
        patch.meeting_keep_audio = choice.keepAudio;
        if (!choice.keepAudio) patch.meeting_audio_retention_days = 0;
      }
      if (Object.keys(patch).length) await onCommitConfig(patch);
      let needed: { provider: string; model: string; lines: string[] } | null = null;
      try {
        needed = (await getNotesProfiles()).notes_model?.meeting_consent ?? null;
      } catch (err) {
        // Drafting still asks at draft time; the meeting itself can start.
        console.warn(`[Meetings] start notes check failed error_type=${errorType(err)}`);
      }
      if (needed) {
        setStartNotice({ choice, provider: needed.provider, model: needed.model, lines: needed.lines });
        setStarting(false);
        return;
      }
      await beginMeeting(choice);
    } catch (err) {
      console.error(`[Meetings] start failed error_type=${errorType(err)}`);
      setStartError(startErrorText(err));
    } finally {
      setStarting(false);
    }
  };

  const beginMeeting = async (choice: StartMeetingChoice, opts: { autoCloudNotes?: boolean } = {}) => {
    const next = await startMeeting(choice.title, opts);
    if (!config.meeting_consent_shown) onConfigChange({ meeting_consent_shown: true });
    setStartOpen(false);
    setRecordingTitle(choice.title || meetingTitle({ title: "" }));
    if (next.meeting_id) setView({ view: "meeting", id: next.meeting_id });
  };

  const answerStartNotice = async (allow: boolean) => {
    if (!startNotice) return;
    const { choice, provider, model } = startNotice;
    setStarting(true);
    setStartError(null);
    try {
      if (allow) await recordNotesConsent(provider, model);
      setStartNotice(null);
      await beginMeeting(choice, allow ? {} : { autoCloudNotes: false });
    } catch (err) {
      console.error(`[Meetings] start failed error_type=${errorType(err)}`);
      setStartNotice(null);
      setStartError(startErrorText(err));
    } finally {
      setStarting(false);
    }
  };

  const handleEnd = async () => {
    try {
      await endMeeting();
    } catch (err) {
      console.error(`[Meetings] end failed error_type=${errorType(err)}`);
      showToast({ message: "Couldn't end the meeting. Try again." });
    }
  };

  const openComputerAudioSettings = async () => {
    try {
      await computerAudioPermissionAction("open-settings");
    } catch (err) {
      console.error(`[Meetings] computer audio settings failed error_type=${errorType(err)}`);
    }
  };

  const openSoundSettings = async () => {
    try {
      const { open } = await import("@tauri-apps/plugin-shell");
      await open("ms-settings:sound");
    } catch (err) {
      console.error(`[Meetings] sound settings open failed error_type=${errorType(err)}`);
    }
  };

  const gated = isLocked || keyMissing || needsSetup;
  const goList = useCallback(() => setView({ view: "list" }), []);

  let content: React.ReactNode = null;
  if (!gated) {
    if (view.view === "settings") {
      content = (
        <MeetingSettings
          config={config}
          onConfigChange={onConfigChange}
          onCommitConfig={onCommitConfig}
          onBack={goList}
          onNavigate={onNavigate}
          send={send}
          subscribe={subscribe}
          connected={connected}
          computerAudioAvailable={state?.computer_audio_available !== false}
          computerAudioPermission={state?.computer_audio_permission ?? null}
          platform={platform}
          advancedCapabilities={advancedCapabilities}
        />
      );
    } else if (view.view === "meeting") {
      content = (
        <MeetingRoute
          key={view.id}
          id={view.id}
          meeting={meeting}
          elapsed={elapsed}
          config={config}
          editor={{ onConfigChange, send, connected, advancedCapabilities }}
          onCommitConfig={onCommitConfig}
          subscribe={subscribe}
          onBack={goList}
          onEnd={() => void handleEnd()}
          onToast={showToast}
          onNavigate={onNavigate}
          onOpenSettings={() => setView({ view: "settings" })}
        />
      );
    } else {
      content = (
        <MeetingsList
          state={state}
          elapsed={elapsed}
          recordingTitle={recordingTitle || meetingTitle({ title: "" })}
          subscribe={subscribe}
          onStart={() => {
            setStartError(null);
            setStartNotice(null);
            setStartOpen(true);
          }}
          onOpen={(id) => setView({ view: "meeting", id })}
          onEnd={() => void handleEnd()}
          onOpenSettings={() => setView({ view: "settings" })}
          onOpenTranscripts={() => onNavigate("transcripts")}
          setup={
            config.meeting_setup_done ? undefined : (
              <MeetingSetup config={config} onCommitConfig={onCommitConfig} subscribe={subscribe} />
            )
          }
        />
      );
    }
  }

  const viewKey = view.view === "meeting" ? `meeting-${view.id}` : view.view;
  // The live meeting fills the content card's height (its transcript scrolls
  // in its own region above the note composer); other views grow with content.
  const fillsCard = !gated && view.view === "meeting" && state?.phase === "recording" && state.meeting_id === view.id;
  const height = fillsCard ? "h-full" : "min-h-full";
  // Mac: a denied System Audio Recording permission records silence, so the
  // Start dialog treats it like unavailable computer audio.
  const computerPermissionBlocked =
    platform === "mac" &&
    (state?.computer_audio_permission === "denied" || state?.computer_audio_permission === "restricted");
  const computerUnavailable = state?.computer_audio_available === false || computerPermissionBlocked;
  const computerUnavailableReason = computerPermissionBlocked
    ? "permission"
    : platform === "mac"
      ? "macos-version"
      : "output-device";

  return (
    <div className={`${height} relative`}>
      {!gated && (
        <AnimatePresence mode="popLayout">
          <motion.div
            key={viewKey}
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            transition={{ type: "tween", duration: 0.15, ease: [0.2, 0, 0, 1] }}
            className={height}
          >
            {content}
          </motion.div>
        </AnimatePresence>
      )}

      <StartMeetingDialog
        open={startOpen && !gated}
        micLabel={meetingMicLabel(config)}
        initialMic={config.meeting_capture_mic ?? true}
        initialComputer={config.meeting_capture_computer ?? true}
        initialKeepAudio={config.meeting_keep_audio ?? true}
        computerAudioUnavailable={computerUnavailable}
        computerAudioUnavailableReason={computerUnavailableReason}
        showConsent={!config.meeting_consent_shown}
        starting={starting}
        error={startError}
        onStart={(choice) => void handleStart(choice, computerUnavailable)}
        onOpenSoundSettings={() =>
          void (computerPermissionBlocked ? openComputerAudioSettings() : openSoundSettings())
        }
        onCancel={() => {
          setStartOpen(false);
          setStartNotice(null);
        }}
        covered={startNotice !== null}
      />
      {startNotice && startOpen && !gated && (
        <NotesConsentDialog
          variant="start"
          provider={providerShortName(startNotice.provider)}
          lines={startNotice.lines}
          busy={starting}
          onAccept={() => void answerStartNotice(true)}
          onCancel={() => void answerStartNotice(false)}
          // Escape backs out to the Start dialog without starting.
          onEscape={() => setStartNotice(null)}
        />
      )}

      <AnimatePresence>
        {needsSetup && !isLocked && (
          <RecoverySetupGate
            key="meetings-recovery-setup-gate"
            platform={platform}
            recordCount={recoveryStatus?.record_count ?? null}
            onSetUp={onOpenRecoverySetup}
          />
        )}
      </AnimatePresence>
      <AnimatePresence>
        {keyMissing && !isLocked && (
          <RecoveryUnlockScreen
            key="meetings-missing-key-screen"
            variant="missing-key"
            platform={platform}
            hasRecoveryPassword={recoveryStatus?.has_recovery_password ?? false}
            hasRecoveryKey={recoveryStatus?.has_recovery_key ?? true}
            initialLockoutSeconds={recoveryStatus?.key_lockout_remaining_seconds ?? 0}
            initialPasswordLockoutSeconds={recoveryStatus?.password_lockout_remaining_seconds ?? 0}
            onUnlocked={() => void recovery?.refresh()}
            onStartFresh={() => onNavigate("transcripts")}
          />
        )}
      </AnimatePresence>
      <AnimatePresence>
        {isLocked && (
          <RecoveryUnlockScreen
            key="meetings-lock-screen"
            initialLockoutSeconds={lockStatus?.lockoutRemainingSeconds ?? 0}
            onUnlocked={() => lockStatus?.refresh()}
          />
        )}
      </AnimatePresence>

      {switchFlow.elements}
      <MeetingToast toast={toast} onDismiss={dismissToast} />
    </div>
  );
}

interface MeetingRouteProps {
  id: string;
  meeting: MeetingStateHandle;
  elapsed: number;
  config: AppConfig;
  editor: MeetingDetailProps["editor"];
  onCommitConfig: (patch: Partial<AppConfig>) => Promise<void>;
  subscribe: (handler: (event: AppEvent) => void) => () => void;
  onBack: () => void;
  onEnd: () => void;
  onToast: (toast: Omit<ToastState, "id">) => void;
  onNavigate: (tab: MeetingsNavTarget) => void;
  onOpenSettings: () => void;
}

/** One meeting: live while it records, the speaker pass while processing,
 *  then the finished page. */
function MeetingRoute({ id, meeting, elapsed, config, editor, onCommitConfig, subscribe, onBack, onEnd, onToast, onNavigate, onOpenSettings }: MeetingRouteProps) {
  const state = meeting.state;
  const live = state?.phase === "recording" && state.meeting_id === id;
  const [record, setRecord] = useState<MeetingRecord | null>(null);
  const [missing, setMissing] = useState(false);
  const [notesProfile, setNotesProfile] = useState<NotesProfile | null>(null);
  // Set while this meeting is being deleted: its change event would otherwise
  // refetch a meeting that is gone.
  const deletingRef = useRef(false);

  const refresh = useCallback(async () => {
    if (deletingRef.current) return;
    try {
      setRecord(await getMeeting(id));
    } catch (err) {
      if (deletingRef.current) return;
      if (err instanceof MeetingApiError && err.status === 404) setMissing(true);
      console.error(`[Meetings] fetch failed error_type=${errorType(err)}`);
    }
  }, [id]);

  useEffect(() => {
    if (!live) void refresh();
  }, [live, refresh]);

  useEffect(
    () =>
      subscribe((event) => {
        if (live) return;
        if (event.type === "meetings.changed" && (event.meeting_id === id || event.meeting_id === null)) void refresh();
      }),
    [subscribe, id, live, refresh],
  );

  useEffect(() => {
    if (missing) onBack();
  }, [missing, onBack]);

  const busyByState = state?.processing?.meeting_id === id;
  const processing =
    !live && (busyByState || (record !== null && (record.state === "processing" || record.state === "recovering" || record.state === "recording")));

  const autoDraft =
    (config.meeting_auto_draft_notes ?? false) && config.enhancement_enabled && config.meeting_notes_mode !== "off";
  useEffect(() => {
    if (!processing || !autoDraft) return;
    let cancelled = false;
    getNotesProfiles()
      .then((res) => {
        if (cancelled) return;
        const want = config.meeting_notes_profile_id || res.default_id;
        setNotesProfile(res.profiles.find((p) => p.id === want) ?? null);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [processing, autoDraft, config.meeting_notes_profile_id]);

  const notesLabel = useMemo(() => {
    if (!autoDraft) return null;
    if (!notesProfile) return "";
    return `${notesProfile.name} · ${notesProfile.kind === "cloud" ? "Cloud" : "Local"}`;
  }, [autoDraft, notesProfile]);

  if (live && state) {
    return (
      <LiveMeeting
        meetingId={id}
        state={state}
        elapsed={elapsed}
        micLabel={meetingMicLabel(config)}
        mic={{
          value: config.audio_input_device ?? "",
          selectionMode: config.audio_input_device_selection_mode,
          onSaved: onCommitConfig,
        }}
        subscribe={subscribe}
        onEnd={onEnd}
        onToast={onToast}
      />
    );
  }
  if (processing) {
    return <ProcessingView record={record} state={state} notesLabel={notesLabel} onBack={onBack} />;
  }
  if (!record) return null;
  return (
    <MeetingDetail
      record={record}
      state={state}
      config={config}
      editor={editor}
      onCommitConfig={onCommitConfig}
      subscribe={subscribe}
      onBack={onBack}
      onRefresh={refresh}
      onToast={onToast}
      onNavigate={onNavigate}
      onOpenSettings={onOpenSettings}
      onDeleted={onBack}
      onDeleting={(pending) => {
        deletingRef.current = pending;
      }}
    />
  );
}
