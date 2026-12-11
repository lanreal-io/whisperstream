import type { CSSProperties } from "react";
import type { LiveSpeakerSpan, MeetingSpeaker, MeetingSummary, MeetingTurn, MeetingWord } from "../../lib/api/meetings";

// Meeting presentation helpers. Everything here handles meeting content
// (names, transcript text): never log the values.

export const UNTITLED_MEETING = "Untitled meeting";

export function meetingTitle(m: { title: string }): string {
  return m.title.trim() || UNTITLED_MEETING;
}

/** "Today, 10:02 AM", "Yesterday, 9:30 AM", else "Nov 3, 4:00 PM". */
export function formatMeetingWhen(createdAtMs: number, now: Date = new Date()): string {
  const d = new Date(createdAtMs);
  const time = d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  const startOfDay = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((startOfDay(now) - startOfDay(d)) / 86_400_000);
  if (days === 0) return `Today, ${time}`;
  if (days === 1) return `Yesterday, ${time}`;
  return `${d.toLocaleDateString(undefined, { month: "short", day: "numeric" })}, ${time}`;
}

/** "32 min"; under a minute it is seconds ("8 sec"). */
export function formatMeetingLength(durationMs: number | null): string {
  const ms = Math.max(0, durationMs ?? 0);
  if (ms < 59_500) return `${Math.max(1, Math.round(ms / 1000))} sec`;
  return `${Math.round(ms / 60_000)} min`;
}

/** "01:42" (or "1:02:03" past an hour), tabular. */
export function formatClock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n: number) => n.toString().padStart(2, "0");
  return h > 0 ? `${h}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}

export function turnText(turn: MeetingTurn): string {
  return turn.words.map((w) => w.text).join(" ").trim();
}

/** Speakers in display order: stored speakers, then any that appear only in
 *  turns (live channel speakers before anyone named them). */
export function orderedSpeakers(speakers: MeetingSpeaker[], turns: MeetingTurn[] = [], provisional = false): MeetingSpeaker[] {
  const out = [...speakers];
  const known = new Set(out.map((s) => s.id));
  for (const t of turns) {
    if (!known.has(t.speaker_id)) {
      known.add(t.speaker_id);
      out.push({ id: t.speaker_id, display_name: null, provisional });
    }
  }
  return out;
}

/** The fallback label for an unnamed speaker. A final speaker's label comes
 *  from its id (`s3` -> "Speaker 3"), never its position, so naming or merging
 *  one speaker never renumbers the others. Ids without that form (live channel
 *  speakers) keep their positional label. The backend applies the same rule. */
export function speakerLabel(id: string, position: number): string {
  const m = /^s(\d+)$/.exec(id);
  return `Speaker ${m ? Number(m[1]) : position + 1}`;
}

/** Display names keyed by id; unnamed speakers get `speakerLabel`. */
export function speakerNames(speakers: MeetingSpeaker[]): Record<string, string> {
  const names: Record<string, string> = {};
  speakers.forEach((s, i) => {
    names[s.id] = s.display_name?.trim() || speakerLabel(s.id, i);
  });
  return names;
}

/** Speakers that still have at least one turn. Empty speakers (every turn
 *  reassigned away) stay in the record but are hidden from lists and counts. */
export function speakersWithTurns<T extends { id: string }>(speakers: T[], turns: MeetingTurn[]): T[] {
  const used = new Set(turns.map((t) => t.speaker_id));
  return speakers.filter((s) => used.has(s.id));
}

/** True when nothing was transcribed. */
export function hasNoSpeech(turns: MeetingTurn[]): boolean {
  return !turns.some((t) => t.words.some((w) => w.text.trim()));
}

/** Tint slot 1..6. Stable per id (`s4` -> 4, `mic` -> 1, `computer` -> 2) so a
 *  merge or rename never recolours the remaining speakers. */
export function speakerTint(id: string, fallbackIndex = 0): number {
  if (id === "mic") return 1;
  if (id === "computer") return 2;
  const m = /(\d+)$/.exec(id);
  const n = m ? Number(m[1]) : fallbackIndex + 1;
  return ((Math.max(1, n) - 1) % 6) + 1;
}

export const spkVar = (tint: number): CSSProperties => ({ ["--c" as string]: `var(--spk-${tint})` });

export const spkInk = "color-mix(in srgb, var(--c) var(--spk-ink-mix), var(--color-slate))";
export const spkFill = "color-mix(in srgb, var(--c) var(--spk-tint), transparent)";

/** Speakers whose words are mostly on the microphone channel. */
export function micSpeakerIds(turns: MeetingTurn[]): Set<string> {
  const mic: Record<string, number> = {};
  const all: Record<string, number> = {};
  for (const t of turns) {
    for (const w of t.words) {
      const d = Math.max(0, w.end - w.start) || 0.01;
      all[t.speaker_id] = (all[t.speaker_id] ?? 0) + d;
      if (w.channel === "mic") mic[t.speaker_id] = (mic[t.speaker_id] ?? 0) + d;
    }
  }
  return new Set(Object.keys(all).filter((id) => (mic[id] ?? 0) / all[id] >= 0.5));
}

/** Percentage of words spoken by each speaker. */
export function speakerShares(turns: MeetingTurn[]): Record<string, number> {
  const words: Record<string, number> = {};
  let total = 0;
  for (const t of turns) {
    words[t.speaker_id] = (words[t.speaker_id] ?? 0) + t.words.length;
    total += t.words.length;
  }
  const out: Record<string, number> = {};
  for (const [id, n] of Object.entries(words)) out[id] = total ? Math.round((100 * n) / total) : 0;
  return out;
}

export function turnCount(turns: MeetingTurn[], speakerId: string): number {
  return turns.filter((t) => t.speaker_id === speakerId).length;
}

/** Live turns arrive interleaved by channel; merge them by start time and
 *  drop exact repeats (a batch that is also in a fetched record). */
export function mergeTurns(base: MeetingTurn[], extra: MeetingTurn[]): MeetingTurn[] {
  const key = (t: MeetingTurn) => `${t.speaker_id}|${t.start}|${t.end}`;
  const seen = new Set(base.map(key));
  const out = [...base];
  for (const t of extra) {
    if (seen.has(key(t))) continue;
    seen.add(key(t));
    out.push(t);
  }
  return out.sort((a, b) => a.start - b.start || a.end - b.end);
}

/** Live channel speakers ("mic", "computer"): before streamed speakers reach a
 *  word, it carries its channel. */
export function isChannelSpeaker(id: string): boolean {
  return id === "mic" || id === "computer";
}

interface ChannelSpans {
  spans: LiveSpeakerSpan[]; // sorted by (start, end)
  starts: number[];
  until: number; // end of the latest span: words up to here are identified
  longest: number;
}

function channelSpans(spans: LiveSpeakerSpan[]): Map<string, ChannelSpans> {
  const grouped = new Map<string, LiveSpeakerSpan[]>();
  for (const s of spans) {
    const list = grouped.get(s.channel) ?? [];
    list.push(s);
    grouped.set(s.channel, list);
  }
  const out = new Map<string, ChannelSpans>();
  for (const [channel, list] of grouped) {
    list.sort((a, b) => a.start - b.start || a.end - b.end);
    out.set(channel, {
      spans: list,
      starts: list.map((s) => s.start),
      until: Math.max(...list.map((s) => s.end)),
      longest: Math.max(...list.map((s) => s.end - s.start)),
    });
  }
  return out;
}

/** The span a word belongs to, as `alignment._speaker_for_word`: greatest
 *  overlap, then nearest, then earliest. Overlapping spans start within the
 *  longest span's length before the word, so only those are scanned. */
function speakerForWord(w: MeetingWord, c: ChannelSpans): string {
  const mid = (w.start + w.end) / 2;
  let best: [number, number, number] | null = null;
  let bestId = c.spans[0].speaker_id;
  const consider = (s: LiveSpeakerSpan) => {
    const overlap = Math.max(0, Math.min(w.end, s.end) - Math.max(w.start, s.start));
    const distance = mid < s.start ? s.start - mid : mid > s.end ? mid - s.end : 0;
    const key: [number, number, number] = [-overlap, distance, s.start];
    if (best === null || key[0] < best[0] || (key[0] === best[0] && (key[1] < best[1] || (key[1] === best[1] && key[2] < best[2])))) {
      best = key;
      bestId = s.speaker_id;
    }
  };
  // First span starting at or after the word's end (binary search).
  let lo = 0;
  let hi = c.starts.length;
  while (lo < hi) {
    const m = (lo + hi) >> 1;
    if (c.starts[m] < w.end) lo = m + 1;
    else hi = m;
  }
  let first = lo;
  while (first > 0 && c.starts[first - 1] > w.start - c.longest) first--;
  for (let i = first; i < lo; i++) consider(c.spans[i]);
  if (best !== null && (best as [number, number, number])[0] < 0) return bestId;
  // No span overlaps the word (a gap in the diarization): nearest wins.
  best = null;
  for (const s of c.spans) consider(s);
  return bestId;
}

/** The live view's turns while speakers stream in during recording (backend
 *  `alignment.live_view_turns`). A word its channel's streamed turns have
 *  reached takes the speaker it overlaps most; newer words keep the channel
 *  ("not identified yet"). Like the final transcript, turns are grouped
 *  within each channel (consecutive words of one speaker), then ordered by
 *  time: microphone and computer words interleave (crosstalk, loudspeaker
 *  bleed), so grouping across channels would split every word into its own
 *  turn. Without spans the turns are returned as they are. */
export function liveSpeakerTurns(turns: MeetingTurn[], spans: LiveSpeakerSpan[]): MeetingTurn[] {
  if (!spans.length) return turns;
  const channels = channelSpans(spans);
  const words = turns.flatMap((t) => t.words).sort((a, b) => a.start - b.start || a.end - b.end);
  const out: MeetingTurn[] = [];
  const open = new Map<string, MeetingTurn>();
  for (const w of words) {
    const c = channels.get(w.channel);
    const id = c && (w.start + w.end) / 2 <= c.until ? speakerForWord(w, c) : w.channel;
    const last = open.get(w.channel);
    if (last && last.speaker_id === id) {
      last.words.push(w);
      last.end = Math.max(last.end, w.end);
    } else {
      const turn = { speaker_id: id, start: w.start, end: w.end, words: [w] };
      open.set(w.channel, turn);
      out.push(turn);
    }
  }
  return out.sort((a, b) => a.start - b.start || a.end - b.end);
}

// Drafted note text refers to people only through placeholders: the speaker
// id in braces ("{s2} will send the pricing table"). Storage keeps them; every
// surface renders them with the speaker's current name, so renames and merges
// made after drafting still show. The backend applies the same rule
// (`model.render_note_text`).
const SPEAKER_REF = /\{([A-Za-z][A-Za-z0-9_-]{0,31})\}/g;
const FINAL_ID = /^s\d+$/;

/** The speaker a merged-away id now belongs to (following merge chains). */
export function resolveSpeakerId(id: string, merges: { source_id: string; target_id: string }[] = []): string {
  const into = new Map(merges.map((m) => [m.source_id, m.target_id]));
  const seen = new Set<string>();
  let current = id;
  while (into.has(current) && !seen.has(current)) {
    seen.add(current);
    current = into.get(current) as string;
  }
  return current;
}

/** Names that render note placeholders: the transcript's names, plus each
 *  merged-away speaker under the name of the speaker it was merged into. */
export function noteSpeakerNames(
  names: Record<string, string>,
  merges: { source_id: string; target_id: string }[] = [],
): Record<string, string> {
  const out = { ...names };
  for (const m of merges) {
    const target = resolveSpeakerId(m.source_id, merges);
    if (names[target]) out[m.source_id] = names[target];
  }
  return out;
}

/** Note text with each `{id}` placeholder shown as the speaker's name. An id
 *  that is not a current speaker shows its unnamed label when it has the
 *  final-speaker form; any other braced text stays as typed. */
export function renderNoteText(text: string, names: Record<string, string>): string {
  if (!text.includes("{")) return text;
  return text.replace(SPEAKER_REF, (whole, id: string) => names[id] ?? (FINAL_ID.test(id) ? speakerLabel(id, 0) : whole));
}

const escapeRegExp = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** The stored form of edited note text: each exact current display name of a
 *  speaker (`names`, active speakers only) becomes its placeholder again, so
 *  a later rename still updates it. A name two speakers share is left as
 *  typed, as is "You" (the microphone speaker's label is also the pronoun)
 *  and everything else. */
export function storeNoteText(text: string, names: Record<string, string>): string {
  const byName = new Map<string, string | null>();
  for (const [id, name] of Object.entries(names)) {
    const n = name.trim();
    if (!n || n === "You") continue;
    byName.set(n, byName.has(n) ? null : id);
  }
  const usable = [...byName.entries()].filter((e): e is [string, string] => e[1] !== null);
  if (!usable.length) return text;
  usable.sort((a, b) => b[0].length - a[0].length);
  const pattern = new RegExp(`(?<![\\p{L}\\p{N}_{])(?:${usable.map(([n]) => escapeRegExp(n)).join("|")})(?![\\p{L}\\p{N}_}])`, "gu");
  const ids = new Map(usable);
  return text.replace(pattern, (name) => `{${ids.get(name)}}`);
}

/** First summary sentence for the list, with placeholders shown as names. */
export function firstSummary(m: MeetingSummary): string {
  const s = m.sections?.find((x) => x.id === "summary");
  const text = s?.items?.[0]?.text?.trim() ?? "";
  return renderNoteText(text, noteSpeakerNames(speakerNames(m.speakers ?? []), m.merges ?? []));
}

/** Speech-presence peaks for the player: coverage of words per bucket. */
export function turnPeaks(turns: MeetingTurn[], totalSeconds: number, buckets = 200): number[] {
  const out = new Array<number>(buckets).fill(0);
  if (totalSeconds <= 0) return out;
  const width = totalSeconds / buckets;
  for (const t of turns) {
    for (const w of t.words) {
      const a = Math.max(0, Math.floor(w.start / width));
      const b = Math.min(buckets - 1, Math.floor(w.end / width));
      for (let i = a; i <= b; i++) {
        const lo = Math.max(w.start, i * width);
        const hi = Math.min(w.end, (i + 1) * width);
        out[i] += Math.max(0, hi - lo) / width;
      }
    }
  }
  return out.map((v, i) => (v <= 0 ? 0.06 : Math.min(1, 0.3 + 0.7 * v * (0.75 + 0.25 * Math.abs(Math.sin(i * 1.7))))));
}

/** The speaker talking at `seconds`, or the nearest previous one. */
export function speakerAt(turns: MeetingTurn[], seconds: number): string | null {
  let current: string | null = null;
  for (const t of turns) {
    if (t.start > seconds) break;
    current = t.speaker_id;
  }
  return current;
}

/** Index of the turn that contains (or last starts before) `seconds`. */
export function turnIndexAt(turns: MeetingTurn[], seconds: number): number {
  let idx = turns.length ? 0 : -1;
  turns.forEach((t, i) => {
    if (t.start <= seconds + 0.25) idx = i;
  });
  return idx;
}

/** Human provider name for notes copy. */
export function providerLabel(provider: string): string {
  switch (provider.toLowerCase()) {
    case "gemini":
      return "Google Gemini";
    case "openai":
      return "OpenAI";
    case "anthropic":
      return "Anthropic";
    case "ollama":
      return "Ollama";
    case "local":
      return "this device";
    default:
      return provider || "the cloud provider";
  }
}
