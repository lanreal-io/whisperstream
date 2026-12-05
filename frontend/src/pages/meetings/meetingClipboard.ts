import type { MeetingRecord, NotesSection, NotesSectionId } from "../../lib/api/meetings";
import { formatClock, meetingTitle, noteSpeakerNames, renderNoteText, turnText } from "./meetingFormat";

// Copy notes (rich text with a Markdown fallback) and Copy transcript (speaker
// names plus timestamps). Drafted text's speaker placeholders ("{s2}") are
// copied as current names. Meeting content: never log what is copied.

export const SECTION_TITLES: Record<NotesSectionId, string> = {
  summary: "Summary",
  topics: "Topics",
  decisions: "Decisions",
  action_items: "Action items",
};

/** Label after a decision a later part of the meeting reversed or replaced. */
export const CHANGED_LABEL = "Changed later";

export const SECTION_ORDER: NotesSectionId[] = ["summary", "topics", "decisions", "action_items"];
const ORDER = SECTION_ORDER;

function sections(record: MeetingRecord): NotesSection[] {
  return ORDER.map((id) => record.sections.find((s) => s.id === id)).filter(
    (s): s is NotesSection => !!s && s.items.some((i) => i.text.trim()),
  );
}

/** Sections with placeholders rendered as names (owners keep their ids). */
function renderedSections(record: MeetingRecord, names: Record<string, string>): NotesSection[] {
  return sections(record).map((s) => ({ ...s, items: s.items.map((i) => ({ ...i, text: renderNoteText(i.text, names) })) }));
}

function ownerName(names: Record<string, string>, id?: string): string | null {
  return id && names[id] ? names[id] : null;
}

/** One line of list text: a drafted item never spans lines, or the list breaks. */
const oneLine = (text: string) => text.replace(/\s*\n\s*/g, " ").trim();

/** Markdown with every block (heading, paragraph, list) separated by a blank
 *  line and every list item on its own line, so it renders as a list. */
export function notesMarkdown(record: MeetingRecord, speakerNames: Record<string, string>): string {
  const names = noteSpeakerNames(speakerNames, record.merges);
  const blocks: string[] = [`# ${meetingTitle(record)}`];
  for (const s of renderedSections(record, names)) {
    blocks.push(`## ${SECTION_TITLES[s.id]}`);
    const items = s.items.filter((i) => i.text.trim());
    if (s.id === "summary") {
      for (const item of items) blocks.push(item.text.trim());
      continue;
    }
    if (s.id === "topics") {
      // Topic titles become subheadings; their points are a list under each.
      let list: string[] = [];
      const flush = () => {
        if (list.length) blocks.push(list.join("\n"));
        list = [];
      };
      for (const item of items) {
        if (item.heading) {
          flush();
          const at = typeof item.at === "number" ? ` (${formatClock(item.at)})` : "";
          blocks.push(`### ${oneLine(item.text)}${at}`);
        } else list.push(`- ${oneLine(item.text)}`);
      }
      flush();
      continue;
    }
    const lines = items.map((item) => {
      const text = oneLine(item.text);
      if (s.id === "decisions") return `- ${text}${item.changed ? ` (${CHANGED_LABEL.toLowerCase()})` : ""}`;
      if (s.id !== "action_items") return `- ${text}`;
      const owner = ownerName(names, item.owner_speaker_id);
      return `- [${item.done ? "x" : " "}] ${text}${owner ? ` (${owner})` : ""}`;
    });
    blocks.push(lines.join("\n"));
  }
  const own = record.notes.trim();
  if (own) blocks.push("## Your notes", own);
  return blocks.join("\n\n") + "\n";
}

const esc = (s: string) =>
  s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c] ?? c);

export function notesHtml(record: MeetingRecord, speakerNames: Record<string, string>): string {
  const names = noteSpeakerNames(speakerNames, record.merges);
  const out = [`<h1>${esc(meetingTitle(record))}</h1>`];
  for (const s of renderedSections(record, names)) {
    out.push(`<h2>${SECTION_TITLES[s.id]}</h2>`);
    const items = s.items.filter((i) => i.text.trim());
    if (s.id === "summary") {
      for (const item of items) out.push(`<p>${esc(item.text.trim())}</p>`);
      continue;
    }
    if (s.id === "topics") {
      let open = false;
      for (const item of items) {
        if (item.heading) {
          if (open) out.push("</ul>");
          open = false;
          const at = typeof item.at === "number" ? ` (${formatClock(item.at)})` : "";
          out.push(`<h3>${esc(oneLine(item.text))}${at}</h3>`);
        } else {
          if (!open) out.push("<ul>");
          open = true;
          out.push(`<li>${esc(oneLine(item.text))}</li>`);
        }
      }
      if (open) out.push("</ul>");
      continue;
    }
    out.push("<ul>");
    for (const item of items) {
      const owner = s.id === "action_items" ? ownerName(names, item.owner_speaker_id) : null;
      const box = s.id === "action_items" ? (item.done ? "&#9745; " : "&#9744; ") : "";
      const changed = s.id === "decisions" && item.changed ? ` <em>(${CHANGED_LABEL.toLowerCase()})</em>` : "";
      out.push(`<li>${box}${esc(oneLine(item.text))}${owner ? ` <em>(${esc(owner)})</em>` : ""}${changed}</li>`);
    }
    out.push("</ul>");
  }
  const own = record.notes.trim();
  if (own) {
    out.push("<h2>Your notes</h2>");
    // Lines written as "- item" or "* item" paste as a real list.
    let list: string[] = [];
    const flush = () => {
      if (list.length) out.push(`<ul>${list.map((l) => `<li>${esc(l)}</li>`).join("")}</ul>`);
      list = [];
    };
    for (const line of own.split(/\n+/)) {
      const bullet = /^\s*[-*\u2022]\s+(.*)$/.exec(line);
      if (bullet) {
        list.push(bullet[1].trim());
      } else {
        flush();
        if (line.trim()) out.push(`<p>${esc(line.trim())}</p>`);
      }
    }
    flush();
  }
  return out.join("");
}

export function transcriptPlainText(record: MeetingRecord, names: Record<string, string>): string {
  const lines: string[] = [];
  for (const t of record.turns) {
    const text = turnText(t);
    if (!text) continue;
    lines.push(`${names[t.speaker_id] ?? t.speaker_id} [${formatClock(t.start)}]`, text, "");
  }
  return lines.join("\n").trimEnd() + "\n";
}

/** Rich text with a Markdown plain-text fallback; plain Markdown when the
 *  WebView has no ClipboardItem. */
export async function copyRich(html: string, markdown: string): Promise<void> {
  const Item = (globalThis as { ClipboardItem?: typeof ClipboardItem }).ClipboardItem;
  if (Item && navigator.clipboard?.write) {
    try {
      await navigator.clipboard.write([
        new Item({
          "text/html": new Blob([html], { type: "text/html" }),
          "text/plain": new Blob([markdown], { type: "text/plain" }),
        }),
      ]);
      return;
    } catch {
      /* Fall back to plain text. */
    }
  }
  await navigator.clipboard.writeText(markdown);
}

export function hasDraftedNotes(record: MeetingRecord): boolean {
  return sections(record).length > 0;
}
