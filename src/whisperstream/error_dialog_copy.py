# Strings are LOCKED copy. Do not paraphrase. Backend-only — the frontend reads these from the WebSocket payload.

COPY = {
    "no_input_device": {
        "title": "No microphone found",
        "message": "Plug in a microphone to start recording.",
    },
    "backend_disconnect": {
        "title": "Whisperstream stopped responding",
        "message": "Restart Whisperstream to recover. Antivirus software can sometimes interrupt it.",
    },
    "model_load_failed": {
        "title": "Couldn't load the speech model",
        "message": "Restart Whisperstream to try again. You can also re-download the model from settings.",
    },
    "audio_capture_unavailable": {
        "title": "Recording unavailable",
        "message": "Audio capture could not finish safely. Quit and reopen Whisperstream before recording again.",
    },
    "audio_capture_failed": {
        "title": "Couldn't start recording",
        "message": "Check that your microphone is connected, then try again.",
    },
    "always_on_failed": {
        "title": "Always-on turned off",
        "message": "Speech detection stopped working. Press your Always-on shortcut to turn it back on.",
    },
    # Issue 115: the microphone went away during an Always-on session.
    "always_on_mic_lost": {
        "title": "Microphone disconnected",
        "message": "Always-on turned off. Reconnect your microphone, then press your Always-on shortcut again.",
    },
    "always_on_mic_failed": {
        "title": "Microphone stopped working",
        "message": "Always-on turned off. Check your microphone, then press your Always-on shortcut again.",
    },
    # Issue 115: the selected microphone was unavailable, so capture used the
    # system default. Shown once until the selected microphone works again.
    "input_fallback": {
        "title": "Used your default microphone",
        "message": "Your selected microphone wasn't available, so Whisperstream recorded with your system default. You can change this in Audio.",
    },
    "input_fallback_always_on": {
        "title": "Using your default microphone",
        "message": "Your selected microphone isn't available, so Always-on is listening with your system default. You can change this in Audio.",
    },
}
