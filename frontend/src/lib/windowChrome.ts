// macOS draws native traffic lights over the main window's top-left corner;
// Windows uses the app's own minimize/close buttons.
export function usesNativeWindowControls(
  navigatorPlatform = typeof navigator === "undefined" ? "" : navigator.platform,
): boolean {
  return /mac/i.test(navigatorPlatform);
}

/** Top margin for an action in a page header's top-right corner. The title
 *  bar band runs across the top of the content card, deeper than the page's
 *  32px top padding: on Windows the TitleBar's drag strip is 40px with the
 *  app's own minimize and close buttons at its right, and on Mac the native
 *  toolbar strip (about 52pt of the window) takes clicks as window drag. The
 *  margin moves the action 16px down, clear of the close button and of both
 *  drag strips. Mac's traffic lights sit over the sidebar, not here. */
export const TITLE_BAR_CLEARANCE = "mt-4";
