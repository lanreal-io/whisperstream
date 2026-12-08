import chatGptLogoWhite from "../../../assets/siwc/chatgpt-logo-white.svg";

/* ChatGPT hero for the 2.2 tour: OpenAI's published mark, unmodified, on the
   tour's own frost haze. OpenAI's brand rules allow the mark only in black or
   white with no effects, so it is black in Light and white in Dark, static,
   with no shadow or tint (--mark-chatgpt). The file is used as a mask so one asset serves both
   themes (same approach as the Enhancement sign-in UI). */

export function ChatGptHero() {
  const mask = `url(${chatGptLogoWhite}) center / contain no-repeat`;
  return (
    <span
      aria-hidden="true"
      data-chatgpt-hero=""
      className="block h-[72px] w-[72px]"
      style={{ background: "var(--mark-chatgpt)", mask, WebkitMask: mask }}
    />
  );
}
