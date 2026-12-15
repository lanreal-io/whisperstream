# Install and recover models offline

Whisperstream 2.0.0.

Whisperstream can use model files that you download yourself or copy from another installation. Use this guide if an in-app download fails, a model link stops working, or you want to prepare a new computer without connecting Whisperstream to the internet.

You need **one speech-recognition model** to dictate. **Local enhancement is optional** and can use Stream-1 Mini, Stream-1 or Customizable. Customizable has two supported Gemma artifacts; you only need one of them.

This guide covers the exact model files supported by Whisperstream. Paths use Windows examples; see [Restore models on a Mac](model-recovery.md#restore-models-on-a-mac) for Mac folders and the models that differ. The PDF and Markdown documentation do not include the model weights. Keep a separate backup of the model files and your installer or source revision and build instructions.

## Model download sources

In-app model downloads use pinned files from Hugging Face. Parakeet, Qwen and
Cohere Transcribe 1 also have the GitHub backups described below. Existing
compatible cached files stay usable. The upstream links in this guide identify
the exact supported artifacts for manual recovery.

## Automatic download backups

For Parakeet v2/v3, Qwen and Cohere Transcribe 1, Whisperstream first tries the pinned Hugging Face files. If that source remains unavailable after retries, it tries the matching upstream sherpa-onnx GitHub release archive linked below. The app verifies the archive against a checksum shipped with the app before unpacking it, then verifies the required model files before installation. It preserves existing nonempty files. Cancellation, disk errors, checksum mismatches and download-policy failures stop the operation instead of switching sources.

Customizable first downloads Unsloth's pinned Gemma 4 E2B Q4_K_M file. If that source remains unavailable, it automatically tries Google's official pinned QAT Q4_0 file through Hugging Face. These are different artifacts with different checksums and may produce different results. The app verifies the downloaded file and checks the artifact it will actually use. Cancellation, disk errors, checksum or size mismatches and download-policy failures stop the operation instead of switching sources. Cohere Transcribe 2 Nano, Cohere Transcribe 2, Stream-1 Mini and Stream-1 have no automatic backup. If the automatic sources fail, use the manual recovery steps below. Only the exact supported artifacts listed here are recognized; a similar name does not make another file compatible.

## Choose what to restore

| What you need | Model | Required format | Approximate space for model files |
| --- | --- | --- | --- |
| Default dictation in Cohere's 14 languages (new installations) | Cohere Transcribe 2 Nano | Whisperstream INT8 ONNX export | 698 MB |
| Best-quality dictation in Cohere's 14 languages | Cohere Transcribe 2 | Whisperstream INT8 ONNX export | 3.00 GB |
| English dictation (installations from before Cohere Transcribe 2) | NVIDIA Parakeet TDT 0.6B v2 | sherpa-onnx INT8 ONNX bundle | 661 MB |
| Dictation in Parakeet's supported non-English languages | NVIDIA Parakeet TDT 0.6B v3 | sherpa-onnx INT8 ONNX bundle | 670 MB |
| Dictation in Qwen's supported languages | Qwen3-ASR 0.6B | sherpa-onnx INT8 ONNX bundle | 987 MB |
| Earlier Cohere model, kept for existing users | Cohere Transcribe 1, 14-language export | sherpa-onnx INT8 ONNX bundle | 2.9 GB |
| Customizable local cleanup | Google Gemma 4 E2B Instruct | GGUF, Q4_K_M | 3.1 GB |
| Automatic backup for Customizable | Google Gemma 4 E2B Instruct QAT | GGUF, Q4_0 | 3.35 GB |
| English dictation cleanup (default) | Stream-1 Mini | GGUF, Q4_K_M | 484 MB |
| More accurate Chat and Email cleanup (optional) | Stream-1 | GGUF, Q4_K_M | 1.27 GB |

Sizes use decimal MB and GB. Windows may display different numbers. Allow additional space if you download an archive and then extract it. Disk space alone does not determine whether a model will run well on your computer.

For the full language list, see [Languages and models](languages-models.md).

## Find the correct storage folder

With the default settings, Whisperstream stores models under:

```text
%LOCALAPPDATA%\Whisperstream
```

Paste that path into File Explorer's address bar. Windows expands `%LOCALAPPDATA%` to the current user's local application-data folder. Create the folder if it does not exist yet.

Speech models go inside its `models` folder. Enhancement models go inside `local-llm`, next to `models`:

```text
Whisperstream\
  models\
    nemo-parakeet-tdt-0.6b-v2-int8\
    nemo-parakeet-tdt-0.6b-v3-int8\
    qwen3-asr-0.6b-int8\
    cohere-transcribe-03-2026-int8\
    cohere-transcribe-2-nano-int8\
    cohere-transcribe-2-int8\
  local-llm\
    gemma-4-E2B-it-Q4_K_M.gguf
    gemma-4-E2B_q4_0-it.gguf
    stream-1-mini-vocabulary-q4_k_m.gguf
    stream-1-vocabulary-q4_k_m.gguf
```

Only create the folders for models you want to install.

**If you changed Model storage location:** use the location shown under **Home > Advanced > Model storage location** as the base instead. For example, if you selected `D:\WhisperstreamModels`, speech models belong in `D:\WhisperstreamModels\models\...` and enhancement files belong in `D:\WhisperstreamModels\local-llm\...`. Do not add another `Whisperstream` folder beneath that base.

**If you use a custom data directory:** `WHISPERSTREAM_DATA_DIR` changes the default base. A saved custom model-storage location still takes precedence. For a normal new installation without either override, use the `%LOCALAPPDATA%` paths in this guide.

## Restore models on a Mac

On a Mac, the default base folder is `~/Library/Application Support/Whisperstream`. In Finder, choose **Go > Go to Folder** and enter the path. Use the same `models` and `local-llm` layout shown above:

```text
~/Library/Application Support/Whisperstream/
  models/
    nemo-parakeet-tdt-0.6b-v2-int8/
    qwen3-asr-0.6b-int8/
    cohere-transcribe-03-2026-int8/
  local-llm/
    gemma-4-E2B-it-Q4_K_M.gguf
    gemma-4-E2B_q4_0-it.gguf
    stream-1-mini-vocabulary-q4_k_m.gguf
    stream-1-vocabulary-q4_k_m.gguf
```

Parakeet v2, Qwen3-ASR, Cohere Transcribe 1, Gemma 4 E2B, Stream-1 Mini and Stream-1 use the same files and checksums as Windows.

Parakeet v3, Cohere Transcribe 2 Nano and Cohere Transcribe 2 are different on a Mac. They run on an Apple silicon engine and use Core ML versions of the models, not the ONNX files in this guide. The ONNX files cannot replace them. Whisperstream downloads each one from a pinned Hugging Face revision, checks every file before use, and has no automatic backup source for them:

| Model | Pinned source | Revision | Approximate size | Folder |
| --- | --- | --- | --- | --- |
| Parakeet v3 | [FluidInference/parakeet-tdt-0.6b-v3-coreml](https://huggingface.co/FluidInference/parakeet-tdt-0.6b-v3-coreml/tree/aed02740059203c4a87495924f685de3722ae9ce) | `aed02740059203c4a87495924f685de3722ae9ce` | 483 MB | `parakeet-tdt-0.6b-v3` |
| Cohere Transcribe 2 Nano | [FluidInference/cohere-transcribe-2.0-nano-coreml](https://huggingface.co/FluidInference/cohere-transcribe-2.0-nano-coreml/tree/98f452ae43451bd13c66d9a9ef697f439c5e8a61), `q8` folder | `98f452ae43451bd13c66d9a9ef697f439c5e8a61` | 585 MB | `cohere-transcribe-2.0-nano-coreml` |
| Cohere Transcribe 2 | [FluidInference/cohere-transcribe-2.0-coreml](https://huggingface.co/FluidInference/cohere-transcribe-2.0-coreml/tree/ac0591f6573091690500983ac4645e098f51cecc), `f16` folder | `ac0591f6573091690500983ac4645e098f51cecc` | 4.34 GB | `cohere-transcribe-2.0-coreml` |

Each folder is stored in:

```text
~/Library/Application Support/FluidAudio/Models/
```

For the two Cohere models, the folder holds these files from the repository's `q8` or `f16` folder, without that folder name: `vocab.json` and `alignment_tokenizer.json`, plus the `cohere_encoder_v3.mlmodelc`, `cohere_decoder_cache_external_v4.mlmodelc` and `cohere_alignment_head.mlmodelc` folders. The repository holds other files that Whisperstream does not use; leave them out. Keep the `.mlmodelc` folders intact. The [Mac Core ML checksums](model-recovery.md#checksums-cohere-transcribe-2-nano-on-a-mac) list every file.

If you moved models with **Model storage location**, these folders are under the folder you chose. To restore one without downloading, copy its complete folder from a working Mac's backup into that location. Otherwise, let Whisperstream download it again.

To check a file's SHA256 on a Mac, run `shasum -a 256` followed by the file path in Terminal.

## Install or restore the files

1. **Quit Whisperstream from its tray menu,** or its menu bar icon on a Mac. Closing its window only hides the app. Wait for any model download to stop before copying files.
2. **Obtain the matching files.** Use your backup, the pinned source linked in the model's section, or the listed upstream archive. You can download on another computer and transfer the files using an external drive.
3. **Extract archives before copying.** Copy the required files into the exact destination below. Preserve Qwen's `tokenizer` subfolder. Avoid adding an extra archive-named folder between the destination and the files.
4. **Check the files.** Compare their sizes and SHA256 checksums with the reference at the end of this guide. Verify every manual copy, including files recovered from an interrupted download.
5. **Start Whisperstream.** Choose the corresponding language and speech model, or complete Local enhancement setup for the cleanup model you restored.

For a new offline installation, install the app, leave it closed, and place the files before first launch. During onboarding, choose a language supported by the speech model you copied. On a new installation, Automatic selection expects Cohere Transcribe 2 Nano for its 14 languages, including English, Parakeet v3 for Parakeet's other supported languages, or Qwen for languages outside both. On a Mac, Nano and Parakeet v3 are the Core ML folders described in [Restore models on a Mac](model-recovery.md#restore-models-on-a-mac). If you intend to use another model, such as Cohere Transcribe 2 or Parakeet for English, finish language setup with the recommended model available, then choose your model in the picker on Home.

Whisperstream checks the expected filenames in its model folders. It reuses existing nonempty files and downloads missing or empty files when you request a model. It does not search Downloads, scan arbitrary folders, or import an archive you select. Its automatic GitHub backup unpacks only the approved archive through the verified downloader.

**A file being detected does not prove it is complete.** Existing files are not fully rehashed during ordinary detection. An interrupted file can be nonempty and still fail to load. If that happens, quit the app and replace the affected file with a verified copy. Do not replace a working model merely to fix an unrelated failed download.

## Cohere Transcribe 2 Nano: default dictation in its languages

Cohere Transcribe 2 Nano, using Whisperstream's own INT8 ONNX export of Cohere's official model. It supports 14 languages: Arabic, Chinese, Dutch, English, French, German, Greek, Italian, Japanese, Korean, Polish, Portuguese, Spanish and Vietnamese. On a Mac it uses the Core ML version described in [Restore models on a Mac](model-recovery.md#restore-models-on-a-mac) instead.

**Destination folder**

```text
%LOCALAPPDATA%\Whisperstream\models\cohere-transcribe-2-nano-int8\
```

**Required files**

```text
preprocessor.onnx
encoder.int8.onnx
encoder.int8.onnx.data
decoder.int8.onnx
tokens.txt
alignment_head.onnx
alignment_tokenizer.json
```

Keep `encoder.int8.onnx.data` beside `encoder.int8.onnx`. The `.data` file contains most of the encoder weights and is required.

**Pinned source:** [whisperstream/cohere-transcribe-2-nano-int8](https://huggingface.co/whisperstream/cohere-transcribe-2-nano-int8/tree/7f020ff42551775b1d74c4eb1b621177fde52790)

**Revision:** `7f020ff42551775b1d74c4eb1b621177fde52790`

The repository also holds LICENSE, NOTICE, README.md and build-receipt.json. The app downloads only the required files, but keep the others with a manual backup. There is no GitHub archive or other compatible export, so restore from a backup of a working installation if the pinned source is unavailable.

**Use it:** On a new installation, choose one of its 14 languages and Automatic selection uses Nano. Otherwise, choose Cohere Transcribe 2 Nano in the model picker on Home.

## Cohere Transcribe 2: best-quality dictation

Cohere Transcribe 2, using Whisperstream's own INT8 ONNX export of Cohere's official model. It supports the same 14 languages as Nano. On a Mac it uses the Core ML version described in [Restore models on a Mac](model-recovery.md#restore-models-on-a-mac) instead.

**Destination folder**

```text
%LOCALAPPDATA%\Whisperstream\models\cohere-transcribe-2-int8\
```

**Required files**

```text
preprocessor.onnx
encoder.int8.onnx
encoder.int8.onnx.data
decoder.int8.onnx
tokens.txt
alignment_head.onnx
alignment_tokenizer.json
```

Keep `encoder.int8.onnx.data` beside `encoder.int8.onnx`. The `.data` file contains most of the encoder weights and is required. Nano's files cannot replace these, even where the names match.

**Pinned source:** [whisperstream/cohere-transcribe-2-int8](https://huggingface.co/whisperstream/cohere-transcribe-2-int8/tree/10604d257fa2731826759a8365f5acc8b0ff51bf)

**Revision:** `10604d257fa2731826759a8365f5acc8b0ff51bf`

The repository holds the same accompanying files as Nano's. There is no GitHub archive or other compatible export.

**Use it:** On Home, choose a supported Dictation Language, then select Cohere Transcribe 2 in the model picker. This enters Manual selection.

## NVIDIA Parakeet v2: English dictation

NVIDIA Parakeet TDT 0.6B v2, converted for sherpa-onnx with INT8 ONNX encoder, decoder and joiner.

**Destination folder**

```text
%LOCALAPPDATA%\Whisperstream\models\nemo-parakeet-tdt-0.6b-v2-int8\
```

**Required files**

```text
encoder.int8.onnx
decoder.int8.onnx
joiner.int8.onnx
tokens.txt
```

**Pinned source:** [csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8](https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8/tree/1ab9323565ddb038682214b292f588070a538ce2)

**Revision:** `1ab9323565ddb038682214b292f588070a538ce2`

**Automatic backup and manual recovery source:** [sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2) on the sherpa-onnx GitHub release. Check the extracted required files against the checksums below before using them.

**Use it:** On Home, choose English. Installations from before Cohere Transcribe 2 use this exact v2 model in Automatic selection. On newer installations, choose NVIDIA Parakeet in the model picker.

## NVIDIA Parakeet v3: multilingual dictation

NVIDIA Parakeet TDT 0.6B v3, converted for sherpa-onnx with INT8 ONNX encoder, decoder and joiner. It supports 25 languages, including English.

**Destination folder**

```text
%LOCALAPPDATA%\Whisperstream\models\nemo-parakeet-tdt-0.6b-v3-int8\
```

**Required files**

```text
encoder.int8.onnx
decoder.int8.onnx
joiner.int8.onnx
tokens.txt
```

**Pinned source:** [csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8](https://huggingface.co/csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/tree/2bda32ec70b097a55adaa07d9a7173915b43cc78)

**Revision:** `2bda32ec70b097a55adaa07d9a7173915b43cc78`

**Automatic backup and manual recovery source:** [sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2) on the sherpa-onnx GitHub release. Check the extracted required files against the checksums below before using them.

**Use it:** On Home, choose a supported non-English language. Automatic selection uses v3 for Parakeet's non-English languages, except that new installations use Cohere Transcribe 2 Nano where it supports the language. Parakeet for English uses v2; copying v3 alone does not satisfy that v2 download check.

## Qwen3-ASR: multilingual dictation

Qwen3-ASR 0.6B, using the sherpa-onnx INT8 export dated 2026-03-25. This is the speech-recognition model, not a Qwen text-generation model.

**Destination folder**

```text
%LOCALAPPDATA%\Whisperstream\models\qwen3-asr-0.6b-int8\
```

**Required files**

```text
conv_frontend.onnx
encoder.int8.onnx
decoder.int8.onnx
tokenizer/vocab.json
tokenizer/merges.txt
tokenizer/tokenizer_config.json
```

Keep the three tokenizer files inside `tokenizer`. Do not flatten that subfolder or substitute the older export from a different repository.

**Pinned source:** [csukuangfj2/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25](https://huggingface.co/csukuangfj2/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25/tree/68818b2313fe77bd06f6a7c5068ff3ef59d02b8a)

**Revision:** `68818b2313fe77bd06f6a7c5068ff3ef59d02b8a`

**Automatic backup and manual recovery source:** [sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2) on the sherpa-onnx GitHub release. Check the extracted required files against the checksums below before using them.

**Use it:** On Home, choose a supported language. Automatic selection uses Qwen when Parakeet does not support that language and, on a new installation, neither does Cohere Transcribe 2 Nano. To use Qwen for another compatible language, open Advanced, turn on Choose speech model manually, and choose Qwen3 ASR.

## Cohere Transcribe 1: earlier Cohere model

Cohere Transcribe 1, using the sherpa-onnx 14-language INT8 ONNX export dated 2026-04-01. It appears in the model picker only while it is downloaded or selected. It uses the same files on Windows and Mac.

**Destination folder**

```text
%LOCALAPPDATA%\Whisperstream\models\cohere-transcribe-03-2026-int8\
```

**Required files**

```text
encoder.int8.onnx
encoder.int8.onnx.data
decoder.int8.onnx
tokens.txt
```

Keep `encoder.int8.onnx.data` beside `encoder.int8.onnx`. The `.data` file contains most of the encoder weights and is required. The local folder name contains `03-2026`, even though the export source is dated `2026-04-01`. Use the destination shown above.

**Pinned source:** [csukuangfj2/sherpa-onnx-cohere-transcribe-14-lang-int8-2026-04-01](https://huggingface.co/csukuangfj2/sherpa-onnx-cohere-transcribe-14-lang-int8-2026-04-01/tree/156a470cf08eefe706a0004f3c52d9ee567ca7a0)

**Revision:** `156a470cf08eefe706a0004f3c52d9ee567ca7a0`

**Automatic backup and manual recovery source:** [sherpa-onnx-cohere-transcribe-14-lang-int8-2026-04-01.tar.bz2](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-cohere-transcribe-14-lang-int8-2026-04-01.tar.bz2) on the sherpa-onnx GitHub release. Check the extracted required files against the checksums below before using them.

**Use it:** Restore the files, restart Whisperstream, choose a supported Dictation Language, then select Cohere Transcribe 1 in the model picker. This enters Manual selection. It uses the selected language for recognition. Automatic selection does not choose it.

## Gemma 4 E2B: Customizable local enhancement

Google Gemma 4 E2B Instruct (the E2B-it model), using Unsloth's Q4_K_M GGUF. Whisperstream calls it Customizable in the Local model picker.

**Destination folder**

```text
%LOCALAPPDATA%\Whisperstream\local-llm\
```

**Required files**

```text
gemma-4-E2B-it-Q4_K_M.gguf
```

Download the single `Q4_K_M` file listed above. Whisperstream uses this model for text only, so no vision projector (`mmproj`) file is needed. Its runtime and chat template come with the app.

**Pinned source:** [unsloth/gemma-4-E2B-it-GGUF](https://huggingface.co/unsloth/gemma-4-E2B-it-GGUF/tree/0314792d7f1f7e229411f620751375812bb9faf2)

**Revision:** `0314792d7f1f7e229411f620751375812bb9faf2`

**Use it:** Open Enhancement, choose Local, and run the speed check for Customizable (Gemma 4 E2B). This file is for text cleanup; it does not replace a speech-recognition model.

## Gemma 4 E2B QAT: automatic Google backup

Google's official Gemma 4 E2B Instruct QAT Q4_0 GGUF is the automatic backup for Customizable when its primary source is unavailable. Its weights, size and checksum differ from Unsloth's Q4_K_M file above, and results may differ. Both appear as the same Customizable choice in the app.

**Destination folder**

```text
%LOCALAPPDATA%\Whisperstream\local-llm\
```

**Required files**

```text
gemma-4-E2B_q4_0-it.gguf
```

Keep this exact filename. Do not rename it to the Unsloth model's filename or overwrite that model. No vision projector (`mmproj`) file is needed for text cleanup; the app supplies the runtime and chat template.

**Pinned source:** [google/gemma-4-E2B-it-qat-q4_0-gguf](https://huggingface.co/google/gemma-4-E2B-it-qat-q4_0-gguf/tree/675cff42a74c774d6cb76f76d8eacb49b48c9b93)

**Revision:** `675cff42a74c774d6cb76f76d8eacb49b48c9b93`

**Use it:** Open Enhancement, choose Local, and run the speed check for **Customizable**. The app checks the Gemma artifact it will use; a result for the other artifact does not qualify this file. An automatic Google fallback remembers that file. If no saved artifact choice exists and both files are present, the app prefers Unsloth. If only one supported file is present, it uses that file. Keep the file you intend to use and verify its checksum; do not overwrite or rename a working model to force a different variant.

## Stream-1 Mini: local enhancement

Whisperstream's own dictation cleanup model, fine-tuned from Qwen3-0.6B-Base. It is the default local enhancement model.

**Destination folder**

```text
%LOCALAPPDATA%\Whisperstream\local-llm\
```

**Required files**

```text
stream-1-mini-vocabulary-q4_k_m.gguf
```

Keep the exact filename, including lowercase `q4_k_m`. The vocabulary revision has a distinct filename so an older E model is not reused with new prompts. Do not rename an older Mini file to this name. Plain Qwen3-0.6B is not Stream-1 Mini. Whisperstream supplies the model's built-in cleanup prompts and settings.

**Pinned source:** [whisperstream/stream-1-mini](https://huggingface.co/whisperstream/stream-1-mini/tree/ee30dd90bd346d781d0e420d3c6c23244798e7b9)

**Revision:** `ee30dd90bd346d781d0e420d3c6c23244798e7b9`

**Use it:** Open Enhancement and choose Local. The speed check runs for Stream-1 Mini. It supports English Chat and Email cleanup. It does not provide speech recognition or Code-profile enhancement.

## Stream-1: local enhancement

Whisperstream's larger dictation cleanup model, fine-tuned from Qwen3.5-2B. It uses the same cleanup prompts as Stream-1 Mini and is optional; Stream-1 Mini remains the default.

**Destination folder**

```text
%LOCALAPPDATA%\Whisperstream\local-llm\
```

**Required files**

```text
stream-1-vocabulary-q4_k_m.gguf
```

Keep the exact filename, including lowercase `q4_k_m`. Do not rename a Stream-1 Mini file to this name; they are different models. Plain Qwen3.5-2B is not Stream-1. Whisperstream supplies the model's built-in cleanup prompts and settings.

**Pinned source:** [whisperstream/stream-1](https://huggingface.co/whisperstream/stream-1/tree/3cf986bb6a4612484c9b7330c7b24c03cd34e67c)

**Revision:** `3cf986bb6a4612484c9b7330c7b24c03cd34e67c`

**Use it:** Open Enhancement, choose Local, choose **Stream-1** in the model picker, and run its speed check. It supports Chat and Email cleanup. It does not provide speech recognition or Code-profile enhancement.

## If a model link stops working

Try these options in order:

1. **Restore your own backup.** A verified copy from a working installation is sufficient. You do not need to register its download with Whisperstream.
2. **Look for the exact export or filename.** The repository names, revisions and file lists above identify the expected artifacts even if the original page moves. For Parakeet, Qwen and Cohere Transcribe 1, the linked sherpa-onnx release archives provide another place to look. Cohere Transcribe 2 and Nano have no other source, so keep your own backup.
3. **Verify a mirror against this guide.** Matching SHA256 values establish that the required files are the same bytes as the supported payload. Keep accompanying model licenses and notices with your backup.

A similar model name is not enough. A PyTorch or Safetensors download cannot replace an ONNX bundle or GGUF file. FP16, another quantization, a different model size, a different ONNX conversion, or a newer revision may require app changes. Renaming those files does not make them compatible.

If the exact payload is unavailable, choose another supported model for your language. If only enhancement is affected, leave AI Enhancement off and continue using ordinary dictation. Whisperstream's built-in download links cannot be changed in Settings; manually copying the supported files avoids relying on those links.

## Use one local enhancement model

Stream-1 Mini, Stream-1 and Customizable can each be set up alone. Customizable needs one of the supported Gemma files, not both.

1. Copy the GGUF file for the model you want into `local-llm`.
2. Restart Whisperstream and open **Enhancement**.
3. Choose **Local**. Turning on local cleanup checks Stream-1 Mini. To use Stream-1 or Customizable instead, choose it in the model picker; Whisperstream checks that model.
4. Select **Start speed check**. Whisperstream reuses the file you copied and checks that model on your computer. If you chose Stream-1 or Customizable and it is not fast enough, Whisperstream also checks Stream-1 Mini, downloading it if it is missing, so you can compare the two results.
5. Follow the result to select the model. A passing result lets you use it. A slow-but-usable result requires **Use it anyway**. A model that is too slow has no override.

Each model needs its own speed check on the computer where you will use it. Restoring a GGUF file does not transfer another computer's performance result. A failed download does not mean your computer is too slow, and one model's result does not qualify another.

The app supplies the local `llama-server` engine. If the engine itself is missing or damaged, restore or reinstall the official app. Copying more GGUF files will not repair it. If local cleanup cannot run, turn off **AI Enhancement** to keep dictating with your installed speech model.

## Troubleshoot a restored model

| What you see | What to check |
| --- | --- |
| Whisperstream still offers a download | Confirm the selected model and version, the model-storage base, exact folder name, and every required file. A v3 folder does not satisfy a v2 selection. Restart after copying files. |
| A model is detected but will not load | Check the SHA256 values. The files may be incomplete, from different exports, or the wrong format. |
| A Cohere model will not load | For Cohere Transcribe 1 or 2, check that the large `encoder.int8.onnx.data` file is present beside its ONNX file. For Transcribe 2 and Nano, check `preprocessor.onnx` and that the files came from the matching folder. On a Mac, check the Core ML folder against its checksums. |
| Qwen will not load | Check `conv_frontend.onnx` and all three files under `tokenizer`. |
| Files are unexpectedly tiny | Check that you downloaded the actual weights, not a Git LFS pointer, web page, or shortcut. |
| Local cleanup tries to download an unwanted model | Cancel and start a speed check for only the model you have installed. |
| Recognition uses the wrong language | Check Dictation Language. Cohere models require the chosen language; keep each recording to one language. |
| Dictation works but cleanup does not | Speech recognition and enhancement use different models. Verify the GGUF location and complete that cleanup model's speed check. |

## Verify downloaded files

Windows PowerShell can calculate SHA256 without installing another tool. For example, to check Stream-1 Mini in the default location:

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath "$env:LOCALAPPDATA\Whisperstream\local-llm\stream-1-mini-vocabulary-q4_k_m.gguf"
```

Compare the returned `Hash` with the reference below. Uppercase and lowercase letters mean the same thing. Substitute the actual file path when checking another model or a custom storage location. Hashing a large file can take a little time.

The byte sizes below help spot an incomplete download, but matching size alone is not verification. The checksums apply to each extracted file, not to a containing ZIP or tar archive.

### Checksums: NVIDIA Parakeet v2

**`encoder.int8.onnx`** (652,184,296 bytes)

```text
a32b12d17bbbc309d0686fbbcc2987b5e9b8333a7da83fa6b089f0a2acd651ab
```

**`decoder.int8.onnx`** (7,257,753 bytes)

```text
b6bb64963457237b900e496ee9994b59294526439fbcc1fecf705b31a15c6b4e
```

**`joiner.int8.onnx`** (1,739,080 bytes)

```text
7946164367946e7f9f29a122407c3252b680dbae9a51343eb2488d057c3c43d2
```

**`tokens.txt`** (9,384 bytes)

```text
ec182b70dd42113aff6c5372c75cac58c952443eb22322f57bbd7f53977d497d
```

### Checksums: NVIDIA Parakeet v3

**`encoder.int8.onnx`** (652,184,281 bytes)

```text
acfc2b4456377e15d04f0243af540b7fe7c992f8d898d751cf134c3a55fd2247
```

**`decoder.int8.onnx`** (11,845,275 bytes)

```text
179e50c43d1a9de79c8a24149a2f9bac6eb5981823f2a2ed88d655b24248db4e
```

**`joiner.int8.onnx`** (6,355,277 bytes)

```text
3164c13fc2821009440d20fcb5fdc78bff28b4db2f8d0f0b329101719c0948b3
```

**`tokens.txt`** (93,939 bytes)

```text
d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d
```

### Checksums: Qwen3-ASR

**`conv_frontend.onnx`** (44,148,281 bytes)

```text
d22dc4423e0940e49884e903d2ea2f7e5567c14fc1aed97e4e26d6b8f208ef9e
```

**`encoder.int8.onnx`** (182,491,662 bytes)

```text
60748d3e6744a57c9c91e1b17424a6c2990567e8adceb0783940c03ed98fa9d9
```

**`decoder.int8.onnx`** (755,914,231 bytes)

```text
4f6885be5959ae26af3089d38ee7972c5fafbeeb1cf8d5e76eab6d8b61ca5771
```

**`tokenizer/vocab.json`** (2,776,833 bytes)

```text
ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910
```

**`tokenizer/merges.txt`** (1,671,853 bytes)

```text
8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5
```

**`tokenizer/tokenizer_config.json`** (12,487 bytes)

```text
4942d005604266809309cabc9f4e9cb89ce855d59b14681fdc0e1cc62ea26c4c
```

### Checksums: Cohere Transcribe 2 Nano

**`preprocessor.onnx`** (1,192,392 bytes)

```text
f6697a6ba5b9da705ca5c1ccef65e3fd2fb103314a4312b7cc0d437bb78dd362
```

**`encoder.int8.onnx`** (956,241 bytes)

```text
f0deef47fc29e9a4d898e3d160b91c4ba20b636e527fd107d106e1a2a09a7f5b
```

**`encoder.int8.onnx.data`** (537,008,128 bytes)

```text
326e22aea5242255844481cb01387d113edd91e9ea34702b5dbbf8a44e8e8e0c
```

**`decoder.int8.onnx`** (152,231,047 bytes)

```text
d84eac911e7b8dfca722ad380c5518503394430de207decec11849077bab82c5
```

**`tokens.txt`** (223,816 bytes)

```text
bedf00e8209e227e3567f11b6cf86be3c555676abf96434f2f3113e6a1238b9b
```

**`alignment_head.onnx`** (53,811,311 bytes)

```text
7fa78acacceb734596b73bc552d3a251e81235e5eea2005caebb29fc14a7fe22
```

**`alignment_tokenizer.json`** (1,639,617 bytes)

```text
f8cc0473d6eddf38289a2084c3a12bbf211911ff95819fe5f3ee43c113bb1587
```

### Checksums: Cohere Transcribe 2

**`preprocessor.onnx`** (1,192,392 bytes)

```text
f6697a6ba5b9da705ca5c1ccef65e3fd2fb103314a4312b7cc0d437bb78dd362
```

**`encoder.int8.onnx`** (2,049,716 bytes)

```text
dee8565df1f8e472e301b199d491f3ec432e99a5b3daa9a3845fddb1184e5032
```

**`encoder.int8.onnx.data`** (2,924,816,384 bytes)

```text
1fc37a41ffcc8066db2286dcc037ddea1898e24fff991e7218e037dcd2c32b3d
```

**`decoder.int8.onnx`** (218,470,177 bytes)

```text
abe9dbfbca87540175bc45c1bbac4dc5ad59c913a8186c225869cb24913492e5
```

**`tokens.txt`** (223,816 bytes)

```text
bedf00e8209e227e3567f11b6cf86be3c555676abf96434f2f3113e6a1238b9b
```

**`alignment_head.onnx`** (84,983,919 bytes)

```text
f03aa68205981629e865ee80a17d09b956e3646ba117bea25721906e1c9715a1
```

**`alignment_tokenizer.json`** (1,639,617 bytes)

```text
f8cc0473d6eddf38289a2084c3a12bbf211911ff95819fe5f3ee43c113bb1587
```

### Checksums: Cohere Transcribe 1

**`encoder.int8.onnx`** (3,090,822 bytes)

```text
cf704f8cfa90e3f0a76f9ffc05998bdf00ba9ae983192c14a85a3a5eb008b367
```

**`encoder.int8.onnx.data`** (2,731,503,072 bytes)

```text
bcf1b7148c8518ae52df1ad2d2fc2b4e89261ea23e6c874eef1d9f55bcbaa4a3
```

**`decoder.int8.onnx`** (153,250,705 bytes)

```text
8372ca6c8ff4db8b916ca3592f5c757a715e691b9edec751ba19b29fc854baf9
```

**`tokens.txt`** (207,437 bytes)

```text
013ede043ae2480e3a9205cc34550d9686100cc682bacc90f702facdfbb93035
```

### Checksums: Gemma 4 E2B

**`gemma-4-E2B-it-Q4_K_M.gguf`** (3,106,738,272 bytes)

```text
740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8
```

### Checksums: Gemma 4 E2B QAT (Google)

`gemma-4-E2B_q4_0-it.gguf` (3,349,516,256 bytes)

```text
fa401b55b07ee70a54c6dae3903c783a6e65064312529ea57175cb5f8dec6634
```

### Checksums: Stream-1 Mini

**`stream-1-mini-vocabulary-q4_k_m.gguf`** (484,215,648 bytes)

```text
32bef61bdbc98787ac278d96a2aad120a9fc61f588f1f0a4746441e9d6d89ae7
```

### Checksums: Stream-1

**`stream-1-vocabulary-q4_k_m.gguf`** (1,274,396,320 bytes)

```text
b05e4f27b1cd0b274503866387c35eee8328795f1e3ba0c94bd6bda4d3f671e3
```

### Checksums: Cohere Transcribe 2 Nano on a Mac

Paths are relative to `cohere-transcribe-2.0-nano-coreml`.

| File | Bytes | SHA256 |
| --- | --- | --- |
| `alignment_tokenizer.json` | 1,639,617 | `f8cc0473d6eddf38289a2084c3a12bbf211911ff95819fe5f3ee43c113bb1587` |
| `cohere_alignment_head.mlmodelc/analytics/coremldata.bin` | 243 | `80194757ad5bf93ade57a102ee9c1dd9af4537eb0d7090d47fcd88b0c2100f4f` |
| `cohere_alignment_head.mlmodelc/coremldata.bin` | 738 | `3477c0b78200a83872070a506e9dd0ab75118866750d23a3dccd5e35e4960abe` |
| `cohere_alignment_head.mlmodelc/metadata.json` | 3,485 | `55194e468d8359eb432a81b07a4cabe459aeaac8b75d777457e10eb862c206b3` |
| `cohere_alignment_head.mlmodelc/model.mil` | 55,308 | `7574ddbac4741b9bcd635998a5f2f1111e0d191db3e5e971de5c6fc900e54561` |
| `cohere_alignment_head.mlmodelc/weights/weight.bin` | 53,796,416 | `f7d7d7f7b0554a406c1955d85b8a018df8e9460b08c18aae1d60f19a93540f2e` |
| `cohere_decoder_cache_external_v4.mlmodelc/analytics/coremldata.bin` | 243 | `a41164899ccfa5303fe62d87796f4bf5df43bb415d72abc46f7b88c8b9d0cb08` |
| `cohere_decoder_cache_external_v4.mlmodelc/coremldata.bin` | 1,127 | `00c43be36ed504cc3a3b32c1e7b16e8ed41c9d8e55fdcf4a16f7def5a191cbba` |
| `cohere_decoder_cache_external_v4.mlmodelc/metadata.json` | 8,703 | `75d4b5b4eaa8b5f590ec34092cb14fbf9b48de09f726930c09ddceb14c357008` |
| `cohere_decoder_cache_external_v4.mlmodelc/model.mil` | 193,766 | `e01bc229146924fb5a8f5aa72f104dfd263ebe360189cc4a99815296ce29d386` |
| `cohere_decoder_cache_external_v4.mlmodelc/weights/weight.bin` | 167,981,120 | `466109cd7329c4c821a9dcd6fe100280aa07a64c7f2882a40788243d6403417f` |
| `cohere_encoder_v3.mlmodelc/analytics/coremldata.bin` | 243 | `c467108ec9242bedfdc18019cd433fd7af1aeaeee579b1ca7282f7cb78cc0287` |
| `cohere_encoder_v3.mlmodelc/coremldata.bin` | 758 | `a8a91233101c67e7cf5b20651960075b78cb84ddfefe5ddcbf2ff364c1505192` |
| `cohere_encoder_v3.mlmodelc/metadata.json` | 3,600 | `35483b73da322692e7900ed793e8aa8430a89da6bc436f021fee4d32a2e4a5ab` |
| `cohere_encoder_v3.mlmodelc/model.mil` | 1,276,775 | `f3e39a468d1056b3aaab655dc1d4a56fc51052c50f5ca75c647e4e72e7b1461a` |
| `cohere_encoder_v3.mlmodelc/weights/weight.bin` | 359,977,728 | `6c7432dab450c7ada136c3b7efaceaac68cbddfba32c0cf664b07e79c8229475` |
| `vocab.json` | 322,131 | `43439bf10b6818ed8df748a119abd0c8bd8d4d783baf5fa470d3a16903311076` |

### Checksums: Cohere Transcribe 2 on a Mac

Paths are relative to `cohere-transcribe-2.0-coreml`.

| File | Bytes | SHA256 |
| --- | --- | --- |
| `alignment_tokenizer.json` | 1,639,617 | `f8cc0473d6eddf38289a2084c3a12bbf211911ff95819fe5f3ee43c113bb1587` |
| `cohere_alignment_head.mlmodelc/analytics/coremldata.bin` | 243 | `3dca19976f6a69fa514335ab7f7d331e4764de30a667963d1951167eca972fab` |
| `cohere_alignment_head.mlmodelc/coremldata.bin` | 738 | `318109c67e3d342972041797efc749e355e759c0638537a92fdd82f5d8572e9d` |
| `cohere_alignment_head.mlmodelc/metadata.json` | 3,489 | `2329a33037e1c8becdfae15239b66eccc614d0e842d8d6cb77e2f7cab386acbe` |
| `cohere_alignment_head.mlmodelc/model.mil` | 55,317 | `8e8d58c43a7e0bbab28ab546fe5cf4f53386091d395e6c496b44c0595844f839` |
| `cohere_alignment_head.mlmodelc/weights/weight.bin` | 84,969,024 | `c2b334e9ea35e62542153ff8e3408cf215150f1257641a3cc64979ec2b91617f` |
| `cohere_decoder_cache_external_v4.mlmodelc/analytics/coremldata.bin` | 243 | `7814dded2fa1a5524e30dd2e87934ec579a8c0b5fb3341d291a5f90503e48330` |
| `cohere_decoder_cache_external_v4.mlmodelc/coremldata.bin` | 1,623 | `2461fb31228666b2549d11e941bee7ce44c573ea67d35d9edf1d27d129b615ba` |
| `cohere_decoder_cache_external_v4.mlmodelc/metadata.json` | 13,796 | `a198213d7a1073798dc459314c8e88659749b090f3caff2efee2b46baefefc1e` |
| `cohere_decoder_cache_external_v4.mlmodelc/model.mil` | 375,594 | `bd8c92dc04b7ec56b48af6f34590939ac11b424853c1db406d408357d7703394` |
| `cohere_decoder_cache_external_v4.mlmodelc/weights/weight.bin` | 302,232,128 | `d71006f19f7e9cd97f866df295583a691e7613a2de032f30d108628291e433b0` |
| `cohere_encoder_v3.mlmodelc/analytics/coremldata.bin` | 243 | `699b1f2afbe09908a18ef8687ef5a1eeb1cee9904fe6cb2a8a703e8e82168c0c` |
| `cohere_encoder_v3.mlmodelc/coremldata.bin` | 758 | `cf06615b0fd4142d70ad106540b98c46118774275a802baa4276d3ee1e16df14` |
| `cohere_encoder_v3.mlmodelc/metadata.json` | 3,548 | `14acc0ede98484a08d9a41ebae8251a156cf6ed187ab6ce73167db42152c5a53` |
| `cohere_encoder_v3.mlmodelc/model.mil` | 2,272,105 | `fa911ab22e2bd70f261a1ed79114acce9f7dea8184dcde4b22316ecec6dcd6c1` |
| `cohere_encoder_v3.mlmodelc/weights/weight.bin` | 3,949,896,320 | `60d281eac35b82692881902d0bdb6cb2eeadd0ccd9d56268f69a350f764fac25` |
| `vocab.json` | 322,131 | `43439bf10b6818ed8df748a119abd0c8bd8d4d783baf5fa470d3a16903311076` |

## Keep a recovery backup

After a successful setup, quit Whisperstream and copy the model folders you use to an external drive. Keep them with your installer or source revision, build instructions and this documentation. Back up both `models` and `local-llm` if you use local cleanup. On a Mac, also back up the folders you use under `FluidAudio/Models`. On a new computer, restore the files to that computer's model-storage location and complete its own setup and enhancement speed check.
