# Languages and speech recognition models

Whisperstream 2.0.0.

## Choose a dictation language

Open **Home**, select **Dictation Language**, and choose the language you plan to speak. Whisperstream uses Automatic selection by default: it chooses the recommended speech-recognition model and, if needed, asks before downloading it. Wait for the download to finish before dictating.

The model currently in use appears under **Voice Recognition Model**. On a new installation, Automatic selection uses:

- Cohere Transcribe 2 Nano for the 14 languages it supports, including English.
- NVIDIA Parakeet v3 for Parakeet's other supported languages.
- Qwen3 ASR when neither supports the selected language.

If you installed Whisperstream before version 2.2, updating does not change your speech model. Automatic selection keeps recommending what it did before: Parakeet v2 for English, Parakeet v3 for its other supported languages, and Qwen3 ASR elsewhere. To try the new models, see [Switch to Cohere Transcribe 2](languages-models.md#switch-to-cohere-transcribe-2).

If your current model also supports a new language, Whisperstream may ask whether to keep it or switch to the recommendation. Keeping it turns on Manual selection. If a manually selected model does not support the new language, Whisperstream returns to Automatic and offers the compatible recommendation.

> Important: Keep each recording to one language. Parakeet and Qwen3 ASR normally detect the language for each recording. Cohere Transcribe 2 and Nano detect it while [Detect language automatically](languages-models.md#let-cohere-transcribe-2-detect-the-language) is on; otherwise Cohere models use your selected Dictation Language. Changing languages mid-recording can reduce accuracy.

## Switch languages with a shortcut

If you dictate in more than one language, give each language its own shortcut. Pressing one changes **Dictation Language** and it stays that way, across apps and restarts, until you switch again.

1. On **Home**, select the gear beside **Dictation Language** to open **Language shortcuts**.
2. Select **Add language** and choose a language.
3. Press the keys you want for it, then release them to save.

When you press a language shortcut, the recording indicator shows the language name. Shortcuts work only with a model that uses your selected language: Cohere models (with **Detect language automatically** off for Cohere Transcribe 2 and Nano) and Qwen3 ASR with **Force selected language** on. NVIDIA Parakeet detects the language on its own, so the gear is hidden while it is in use unless you already have shortcuts to remove.

The dialog lists only languages your current model supports, and a shortcut never switches or downloads a model. If the current model can't use a language, the indicator shows **Can't switch**. Enhancement profiles with their own language still use it in their apps.

## Compare speech-recognition models

| Model | Used for | Languages | Approximate download |
|---|---|---|---|
| Cohere Transcribe 2 Nano | Default on new installations in its languages | 14 languages | 750 MB (585 MB on a Mac) |
| Cohere Transcribe 2 | Optional choice for the best accuracy | 14 languages | 3.2 GB (4.3 GB on a Mac) |
| NVIDIA Parakeet v2 | English on installations from before 2.2 | English | 661 MB |
| NVIDIA Parakeet v3 | Default for its languages outside Nano's range | 25 languages | 670 MB |
| Qwen3 ASR | Languages outside Parakeet's and Nano's range | 30 languages | 987 MB |
| Cohere Transcribe 1 | Earlier Cohere model, kept for people who already use it | 14 languages | 2.9 GB |

Cohere Transcribe 2 makes fewer mistakes than Nano, but it takes 3 to 4 times as long to transcribe and uses more memory. Nano is the faster choice for everyday dictation.

After the selected model is downloaded, speech recognition runs on your computer without an internet connection. Selecting a language or model that needs another download opens a confirmation first, showing the model and its download size.

These models produce the raw transcript. For optional cleanup after recognition, see [Enhancement providers](enhancement-providers.md).

## Choose a model manually

Automatic is recommended for most users. To choose a compatible model yourself:

1. On **Home**, open the model picker when alternatives are available.
2. Choose a compatible model. Choosing one enters Manual selection.
3. Open **Advanced** and turn on **Choose speech model manually** to reveal additional compatible choices.

The picker appears when more than one model supports the selected language. In Nano's 14 languages, it labels Cohere Transcribe 2 Nano **Fastest**, Cohere Transcribe 2 **Best quality**, and NVIDIA Parakeet **Legacy**. Choosing Parakeet automatically uses its English or multilingual version as appropriate. Cohere Transcribe 1 appears in the picker only while it is downloaded or selected. Turn off **Choose speech model manually** to return to the recommended model for your language.

On a Mac, Parakeet v3, Cohere Transcribe 2, and Nano use versions built for Apple silicon, so their download sizes differ from Windows. Parakeet v2, Qwen3 ASR, and Cohere Transcribe 1 use the same model files on both.

### Switch to Cohere Transcribe 2

If you used Whisperstream before 2.2, you may see a one-time offer after updating. It appears if you use Cohere Transcribe 1, or if you use Parakeet in one of Nano's languages. Choose one of the offered models to download it, or close the offer to keep your current model. You can switch at any time from the model picker.

If you were using Automatic selection and choose Nano in the offer, Whisperstream stays in Automatic and recommends the new installation defaults from then on. Choosing any other model from the offer or the picker turns on Manual selection.

### Keep filler words

Cohere Transcribe 2 and Nano remove filler words such as "um" and "uh" by default. To keep them, open **Advanced** on **Home** and turn on **Keep filler words**. The setting appears only while one of these two models is in use and does not need another download. Other models are not affected.

### Let Cohere Transcribe 2 detect the language

With **Detect language automatically** on, Cohere Transcribe 2 and Nano recognize the language you speak instead of using **Dictation Language**. **Dictation Language** still decides which model Whisperstream uses. The setting is under **Advanced** on **Home** and appears only while one of these two models is in use.

It is on for new installations. If you had chosen a dictation language before updating to 2.2, it starts off. Cohere Transcribe 1 always uses your selected language.

### Delete models you no longer use

Whisperstream keeps downloaded models when you switch, so switching back does not require another download. To remove one, open the model picker and use **Delete** beside a downloaded model that is not in use. To remove every unused speech-recognition model, open **Advanced** and select **Delete unused models** under **Model storage location**.

A deleted model can be downloaded again later from the picker, except Cohere Transcribe 1: once deleted, it no longer appears in the picker. To restore it, see [Model recovery](model-recovery.md).

## Supported languages

Whisperstream offers 39 dictation languages. **Default model** shows what Automatic selection recommends on a new installation; installations from before 2.2 keep the Parakeet or Qwen3 ASR default they had. Where multiple models are listed, you can choose among them. **Cohere** means Cohere Transcribe 2 Nano and Cohere Transcribe 2, plus Cohere Transcribe 1 if you already have it.

| Language | Supported models | Default model |
|---|---|---|
| Arabic | Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Bulgarian | Parakeet v3 | Parakeet v3 |
| Cantonese | Qwen3 ASR | Qwen3 ASR |
| Chinese | Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Croatian | Parakeet v3 | Parakeet v3 |
| Czech | Parakeet v3, Qwen3 ASR | Parakeet v3 |
| Danish | Parakeet v3, Qwen3 ASR | Parakeet v3 |
| Dutch | Parakeet v3, Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| English | Parakeet v2, Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Estonian | Parakeet v3 | Parakeet v3 |
| Filipino | Qwen3 ASR | Qwen3 ASR |
| Finnish | Parakeet v3, Qwen3 ASR | Parakeet v3 |
| French | Parakeet v3, Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| German | Parakeet v3, Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Greek | Parakeet v3, Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Hindi | Qwen3 ASR | Qwen3 ASR |
| Hungarian | Parakeet v3, Qwen3 ASR | Parakeet v3 |
| Indonesian | Qwen3 ASR | Qwen3 ASR |
| Italian | Parakeet v3, Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Japanese | Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Korean | Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Latvian | Parakeet v3 | Parakeet v3 |
| Lithuanian | Parakeet v3 | Parakeet v3 |
| Macedonian | Qwen3 ASR | Qwen3 ASR |
| Malay | Qwen3 ASR | Qwen3 ASR |
| Maltese | Parakeet v3 | Parakeet v3 |
| Persian | Qwen3 ASR | Qwen3 ASR |
| Polish | Parakeet v3, Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Portuguese | Parakeet v3, Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Romanian | Parakeet v3, Qwen3 ASR | Parakeet v3 |
| Russian | Parakeet v3, Qwen3 ASR | Parakeet v3 |
| Slovak | Parakeet v3 | Parakeet v3 |
| Slovenian | Parakeet v3 | Parakeet v3 |
| Spanish | Parakeet v3, Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |
| Swedish | Parakeet v3, Qwen3 ASR | Parakeet v3 |
| Thai | Qwen3 ASR | Qwen3 ASR |
| Turkish | Qwen3 ASR | Qwen3 ASR |
| Ukrainian | Parakeet v3 | Parakeet v3 |
| Vietnamese | Qwen3 ASR, Cohere | Cohere Transcribe 2 Nano |

## If recognition chooses the wrong language

1. Confirm that **Dictation Language** matches the language you are speaking.
2. Use one language for the entire recording.
3. If Qwen3 ASR repeatedly detects the wrong language, turn on **Choose speech model manually**, select Qwen3 ASR, then turn on **Force selected language**.

**Force selected language** appears only when Qwen3 ASR is manually selected. It tells Qwen which language to listen for instead of detecting it. Returning to Automatic or choosing another model clears this setting.

Cohere models do not show **Force selected language**. If Cohere Transcribe 2 or Nano writes in the wrong language, turn off **Detect language automatically** so they use **Dictation Language**, then check that **Dictation Language** is correct.
