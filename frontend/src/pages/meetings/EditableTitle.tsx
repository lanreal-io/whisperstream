import { useEffect, useRef, useState } from "react";
import { patchMeeting } from "../../lib/api/meetings";
import { errorType } from "../../lib/logCapture";
import { PencilGlyph } from "./icons";
import { UNTITLED_MEETING } from "./meetingFormat";

// Meeting title with an inline rename (pencil). The title is meeting content.

interface EditableTitleProps {
  meetingId: string;
  title: string;
  /** `live`: 15px beside the clock; `page`: the 18px page heading. */
  size: "live" | "page";
  onSaved: () => void;
  onError: () => void;
}

export function EditableTitle({ meetingId, title, size, onSaved, onError }: EditableTitleProps) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(title);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!editing) setDraft(title);
  }, [title, editing]);

  useEffect(() => {
    if (editing) {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [editing]);

  const commit = async () => {
    setEditing(false);
    const next = draft.trim();
    if (next === title.trim()) return;
    try {
      await patchMeeting(meetingId, { title: next });
      onSaved();
    } catch (err) {
      console.error(`[Meetings] title save failed error_type=${errorType(err)}`);
      setDraft(title);
      onError();
    }
  };

  const text = size === "page" ? "text-[18px] font-medium" : "text-[15px] font-medium";
  if (editing) {
    return (
      <input
        ref={inputRef}
        value={draft}
        maxLength={500}
        aria-label="Meeting name"
        placeholder={UNTITLED_MEETING}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={() => void commit()}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            void commit();
          } else if (e.key === "Escape") {
            e.preventDefault();
            setDraft(title);
            setEditing(false);
          }
        }}
        className={`${text} text-slate min-w-0 flex-1 bg-transparent rounded-md px-1 -mx-1`}
      />
    );
  }
  const Heading = size === "page" ? "h2" : "span";
  return (
    <span className="inline-flex items-center gap-2 min-w-0 max-w-full">
      <Heading className={`${text} text-slate truncate`}>{title.trim() || UNTITLED_MEETING}</Heading>
      <button
        type="button"
        aria-label="Rename meeting"
        onClick={() => setEditing(true)}
        className="w-[22px] h-[22px] shrink-0 rounded-full inline-flex items-center justify-center text-steel opacity-60 hover:opacity-100 hover:bg-[var(--surface-hover)] cursor-pointer"
      >
        <PencilGlyph size={13} />
      </button>
    </span>
  );
}
