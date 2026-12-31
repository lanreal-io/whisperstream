# Recording controls and last-transcript actions

Whisperstream 2.0.0.

## Choose how recording starts and stops

Whisperstream gives **Push to Talk** and **Toggle** separate global shortcuts. You can assign either one or use both, then choose the gesture that suits each dictation. The shortcuts work while Whisperstream is running, even when its main window is not focused.

| Control | How it works | New-install default |
|---|---|---|
| **Push to Talk** | Hold the shortcut to record, then release it to stop. | Right Shift |
| **Toggle** | Press once to start recording, then press again to stop. | Not set |

Push to Talk works well for short dictations and precise start and stop control. Toggle is useful for longer dictations when you do not want to hold a key. For hands-free dictation over a longer stretch, see [Dictate hands-free with Always-on](recording-controls.md#dictate-hands-free-with-always-on).

On a Mac, shortcuts use the same keys and appear with macOS symbols. Ctrl is Control (⌃) and Alt is Option (⌥), so Ctrl+Alt+V appears as ⌃⌥V. Shortcuts need Accessibility access; see [Allow access on a Mac](install-get-started.md#allow-access-on-a-mac).

## Assign or clear a shortcut

Open **Controls**, then find **Hotkeys**.

1. Select the shortcut field beside **Push to Talk** or **Toggle**.
2. Press the key or key combination you want.
3. Release all keys to save it.

While the field is listening, press Escape to cancel without changing the saved shortcut. To clear a shortcut, select its field and use the × control that appears.

Whisperstream warns about shortcuts that may conflict with the operating system or another Whisperstream action, but it does not block them. If the system or another app responds instead, choose a different combination. When Push to Talk, Toggle and Always-on all have no shortcut, Controls shows **No recording shortcut is set. Set Push to Talk or Toggle to start dictating.**

To switch dictation languages with a shortcut, see [Languages and models](languages-models.md#switch-languages-with-a-shortcut).

## Start a dictation

- With **Push to Talk**, place the text cursor in the destination, hold the shortcut, wait for the start chime to finish or the indicator to appear, speak, then release it.
- With **Toggle**, place the text cursor in the destination, press the shortcut, wait for the start chime to finish or the indicator to appear, speak, then press it again.
- With the desktop control, select **Start dictation**, speak, then select the checkmark (**Finish and type**).

After you stop recording, Whisperstream processes and inserts the final text.

## Dictate hands-free with Always-on

Always-on keeps listening after one press of its shortcut. Each time you pause, Whisperstream transcribes what you said and types it into the focused window, then keeps listening. It is off until you assign a shortcut.

1. Open **Controls** and expand **Advanced**.
2. Select the shortcut field beside **Always-on** and press the keys you want.
3. Place the text cursor in the destination, press the shortcut, and start speaking.
4. Press the shortcut again to stop. Anything you said since the last pause is typed before listening ends.

The recording indicator stays up for the whole session. Only the Always-on shortcut ends it: Push to Talk, Toggle and Escape do nothing while it is listening. Each pause is handled as a separate dictation. If you switch windows mid-session, later text goes to the newly focused window and follows that app's [profile routing](enhancement-profiles-routing.md).

To adjust timing, select the gear beside the shortcut to open **Always-on settings**. Changes apply right away, including to a running session.

| Setting | What it controls | Default |
|---|---|---|
| **Pause length** | How long to wait after you stop talking before typing, from 0.5 to 5 seconds. | 1.5 seconds |
| **Streaming** | Types during long speech instead of waiting for a pause. | Off |
| **Chunk length** | With Streaming on, how often to type during long speech, from 5 to 30 seconds. | 10 seconds |

If the microphone disconnects or stops working during a session, Always-on turns off and shows **Microphone disconnected** or **Microphone stopped working**. It does not restart by itself: reconnect or check the microphone, then press the Always-on shortcut again. If your selected microphone isn't available when a session starts, Always-on listens with your system default and shows **Using your default microphone**. To choose a different microphone, see [Audio](audio.md).

## Discard a recording

- During a Push to Talk or Toggle recording, press Escape.
- During a recording started from the desktop control, select the × (**Cancel dictation**).

Discarding stops the recording without transcribing, inserting, or saving it. Escape does not control a recording started from the desktop control or an Always-on session.

## Keep the indicator or recording control visible

The recording indicator is on for new installations. To hide or restore it, open **Controls**, find **Recording Indicator**, and turn **Show indicator** off or on. The indicator shows when Whisperstream is recording and when it is processing the result. Whisperstream hides it while a screen reader is active, even when **Show indicator** is on.

To leave a compact recording control on the desktop between dictations, turn on **Keep control visible** in the same section. This setting is off by default and requires **Show indicator**. Point to the compact control to reveal **Start dictation**, then select it.

For provisional words inside the indicator, see [Live Preview](live-preview.md).

## Reuse the most recent dictation

Assign **Paste Last Transcript** under **Controls > Hotkeys** and **Paste Last Transcript (Original)** under **Controls > Advanced**. Then place the cursor where you want the text and press the shortcut.

| Action | What it inserts | New-install default |
|---|---|---|
| **Paste Last Transcript** | The most recent final transcript, including AI enhancement when it ran. | Ctrl+Alt+V |
| **Paste Last Transcript (Original)** | The same dictation before AI enhancement, after normal Dictionary and text-processing rules. | Not set |

These actions are available only after a dictation finishes and while Whisperstream remains running. Restarting the app clears both remembered values. For a lasting record, use [Transcript and audio history](transcript-history.md).

For delivery settings and application compatibility, see [Text insertion and compatibility](text-insertion.md).
