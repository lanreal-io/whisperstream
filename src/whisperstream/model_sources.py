"""Pinned public source catalog for the final edition.

Reviewed against the prior shipped hashes.
No network manifest, credentials or mutable branches.
"""

MODEL_SOURCES = {'nemo-parakeet-tdt-0.6b-v3': {'repo': 'csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8',
                               'revision': '2bda32ec70b097a55adaa07d9a7173915b43cc78',
                               'files': {'encoder.int8.onnx': {'size': 652184281,
                                                               'sha256': 'acfc2b4456377e15d04f0243af540b7fe7c992f8d898d751cf134c3a55fd2247'},
                                         'decoder.int8.onnx': {'size': 11845275,
                                                               'sha256': '179e50c43d1a9de79c8a24149a2f9bac6eb5981823f2a2ed88d655b24248db4e'},
                                         'joiner.int8.onnx': {'size': 6355277,
                                                              'sha256': '3164c13fc2821009440d20fcb5fdc78bff28b4db2f8d0f0b329101719c0948b3'},
                                         'tokens.txt': {'size': 93939,
                                                        'sha256': 'd58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d'}}},
 'nemo-parakeet-tdt-0.6b-v2': {'repo': 'csukuangfj/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8',
                               'revision': '1ab9323565ddb038682214b292f588070a538ce2',
                               'files': {'encoder.int8.onnx': {'size': 652184296,
                                                               'sha256': 'a32b12d17bbbc309d0686fbbcc2987b5e9b8333a7da83fa6b089f0a2acd651ab'},
                                         'decoder.int8.onnx': {'size': 7257753,
                                                               'sha256': 'b6bb64963457237b900e496ee9994b59294526439fbcc1fecf705b31a15c6b4e'},
                                         'joiner.int8.onnx': {'size': 1739080,
                                                              'sha256': '7946164367946e7f9f29a122407c3252b680dbae9a51343eb2488d057c3c43d2'},
                                         'tokens.txt': {'size': 9384,
                                                        'sha256': 'ec182b70dd42113aff6c5372c75cac58c952443eb22322f57bbd7f53977d497d'}}},
 'qwen3-asr-0.6b-int8': {'repo': 'csukuangfj2/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25',
                         'revision': '68818b2313fe77bd06f6a7c5068ff3ef59d02b8a',
                         'files': {'conv_frontend.onnx': {'size': 44148281,
                                                          'sha256': 'd22dc4423e0940e49884e903d2ea2f7e5567c14fc1aed97e4e26d6b8f208ef9e'},
                                   'encoder.int8.onnx': {'size': 182491662,
                                                         'sha256': '60748d3e6744a57c9c91e1b17424a6c2990567e8adceb0783940c03ed98fa9d9'},
                                   'decoder.int8.onnx': {'size': 755914231,
                                                         'sha256': '4f6885be5959ae26af3089d38ee7972c5fafbeeb1cf8d5e76eab6d8b61ca5771'},
                                   'tokenizer/vocab.json': {'size': 2776833,
                                                            'sha256': 'ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910'},
                                   'tokenizer/merges.txt': {'size': 1671853,
                                                            'sha256': '8831e4f1a044471340f7c0a83d7bd71306a5b867e95fd870f74d0c5308a904d5'},
                                   'tokenizer/tokenizer_config.json': {'size': 12487,
                                                                       'sha256': '4942d005604266809309cabc9f4e9cb89ce855d59b14681fdc0e1cc62ea26c4c'}}},
 'cohere-transcribe-03-2026-int8': {'repo': 'csukuangfj2/sherpa-onnx-cohere-transcribe-14-lang-int8-2026-04-01',
                                    'revision': '156a470cf08eefe706a0004f3c52d9ee567ca7a0',
                                    'files': {'encoder.int8.onnx': {'size': 3090822,
                                                                    'sha256': 'cf704f8cfa90e3f0a76f9ffc05998bdf00ba9ae983192c14a85a3a5eb008b367'},
                                              'encoder.int8.onnx.data': {'size': 2731503072,
                                                                         'sha256': 'bcf1b7148c8518ae52df1ad2d2fc2b4e89261ea23e6c874eef1d9f55bcbaa4a3'},
                                              'decoder.int8.onnx': {'size': 153250705,
                                                                    'sha256': '8372ca6c8ff4db8b916ca3592f5c757a715e691b9edec751ba19b29fc854baf9'},
                                              'tokens.txt': {'size': 207437,
                                                             'sha256': '013ede043ae2480e3a9205cc34550d9686100cc682bacc90f702facdfbb93035'}}},
 'gemma4-e2b-instruct': {'repo': 'unsloth/gemma-4-E2B-it-GGUF',
                         'revision': '0314792d7f1f7e229411f620751375812bb9faf2',
                         'files': {'gemma-4-E2B-it-Q4_K_M.gguf': {'size': 3106738272,
                                                                  'sha256': '740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8'}}},
 'supertonic-3-int8-2026-05-11': {'repo': 'csukuangfj2/sherpa-onnx-supertonic-3-tts-int8-2026-05-11',
                                  'revision': 'cca5a0e6c96e1d2c720986bf7e75fcc81dee3ae4',
                                  'files': {'duration_predictor.int8.onnx': {'size': 3700147,
                                                                             'sha256': 'c3eb91414d5ff8a7a239b7fe9e34e7e2bf8a8140d8375ffb14718b1c639325db'},
                                            'text_encoder.int8.onnx': {'size': 36416150,
                                                                       'sha256': 'c7befd5ea8c3119769e8a6c1486c4edc6a3bc8365c67621c881bbb774b9902ff'},
                                            'vector_estimator.int8.onnx': {'size': 78400833,
                                                                           'sha256': '20cd86fa5c6effedfda0e7cffe5b0569ca401c440a0c3a1d72bf39286c0db3fd'},
                                            'vocoder.int8.onnx': {'size': 25991073,
                                                                  'sha256': 'e923d60f53f95eb1ce235f1dc33ec56d9c057823c96fa6f8acf98f32b0da6152'},
                                            'tts.json': {'size': 8253,
                                                         'sha256': '42078d3aef1cd43ab43021f3c54f47d2d75ceb4e75f627f118890128b06a0d09'},
                                            'unicode_indexer.bin': {'size': 262144,
                                                                    'sha256': '8402ca48e5189a8950138580b0fff64db6f072f24ac07cd54ba8b2fbb9883b30'},
                                            'voice.bin': {'size': 517168,
                                                          'sha256': '67d5209b0ee8ce6c74105ffbe12fe6a7628aea3b4ba2fcb308a4a67938a93ce8'},
                                            'LICENSE': {'size': 1070,
                                                        'sha256': '0dfe0d0ba84416fe3879d9a34f4909d8d0137c78d1e95834177b0414ac096fa2'},
                                            'README.md': {'size': 19518,
                                                          'sha256': 'a96c347945f7c8bc1673bea3525b1ac8d36fdde556e1e0a6a186052429caf863'}}},
 'kokoro-82m-fp32-en-us-sherpa-v1_0': {'repo': 'csukuangfj/kokoro-multi-lang-v1_0',
 'revision': 'f7b96bb6bef5c5da4d3aa4f4e0498fbbf62dc78b',
 'files': {'LICENSE': {'size': 11358,
                       'sha256': 'cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30'},
           'README.md': {'size': 730,
                         'sha256': '87359cd32dfdff6dfeb16633b5a116aee3b9ac69dec3302378270a2cab9885b1'},
           'model.onnx': {'size': 325560556,
                          'sha256': 'b40f62b166ac8164b0627ef48a0b358eda0985e272fb03ef5252e7206305da11'},
           'voices.bin': {'size': 28200960,
                          'sha256': '1c5a5b983d3d50d8586d437a51f3faa2da7919ce76a013c081e65671a3447c29'},
           'tokens.txt': {'size': 687,
                          'sha256': '6ebb6bb288f20f3ae8d004d3c2ca27697da27c037d75e81a60e2a6a663f95425'},
           'lexicon-us-en.txt': {'size': 5956885,
                                 'sha256': '7daaab53a181be9885b853a8582bf1838186317e5dadacbcef9c426d6fa0da14'},
           'espeak-ng-data/en_dict': {'size': 166944,
                                      'sha256': '71bd330ba8a2e3e8076e631508208ef49449d6147c17b7bd2b4b1e1468292e35'},
           'espeak-ng-data/phondata': {'size': 550424,
                                       'sha256': '4e0288957874029a8c3c9f41a8f517ad4bf18127046decbdd4b9d1d6807ce3a3'},
           'espeak-ng-data/phonindex': {'size': 39074,
                                        'sha256': '3ca7b8fa3b42624e4b0f152707e7a39245fce569aa99ea47c055d9e622fcf0c4'},
           'espeak-ng-data/phontab': {'size': 55796,
                                      'sha256': '886f3fa402cb0ba73d483aa8ad000af47a6b7cc06293c75a97913fba68a530f6'},
           'espeak-ng-data/intonations': {'size': 2040,
                                          'sha256': '3f8af65fd3eda9759a10f021d61361c120871f463515229c925995c7f90918cc'},
           'espeak-ng-data/lang/gmw/en': {'size': 140,
                                          'sha256': '4605d5330801de3641c6e366d15f129ea1f5ffbce8722642aba01ace07ab9c83'},
           'espeak-ng-data/lang/gmw/en-US': {'size': 257,
                                             'sha256': '41534c2a22df5dd4f1052ff9e1a33a3ea7bff5a26b5c02bdad5ba8ddb7524704'}}}}

# Independent official Google artifact; never substituted for Unsloth's GGUF.
MODEL_SOURCES["gemma4-e2b-google-qat"] = {
    "repo": "google/gemma-4-E2B-it-qat-q4_0-gguf",
    "revision": "675cff42a74c774d6cb76f76d8eacb49b48c9b93",
    "files": {"gemma-4-E2B_q4_0-it.gguf": {
        "size": 3349516256,
        "sha256": "fa401b55b07ee70a54c6dae3903c783a6e65064312529ea57175cb5f8dec6634",
    }},
}

# First-party Stream-1 Mini (Balanced seed 23, Q4_K_M), published on Hugging Face.
STREAM_1_MINI_REVISION = "ee30dd90bd346d781d0e420d3c6c23244798e7b9"
MODEL_SOURCES["stream-1-mini"] = {
    "repo": "whisperstream/stream-1-mini",
    "revision": STREAM_1_MINI_REVISION,
    "files": {"stream-1-mini-vocabulary-q4_k_m.gguf": {
        "size": 484215648,
        "sha256": "32bef61bdbc98787ac278d96a2aad120a9fc61f588f1f0a4746441e9d6d89ae7",
    }},
}

# First-party Stream-1 (Qwen3.5-2B fine-tune, Q4_K_M), published on Hugging Face.
# Needs llama.cpp b11477 or later, which accepts Qwen3.5 files without the
# multi-token-prediction block's tensors.
STREAM_1_REVISION = "3cf986bb6a4612484c9b7330c7b24c03cd34e67c"
MODEL_SOURCES["stream-1"] = {
    "repo": "whisperstream/stream-1",
    "revision": STREAM_1_REVISION,
    "files": {"stream-1-vocabulary-q4_k_m.gguf": {
        "size": 1274396320,
        "sha256": "b05e4f27b1cd0b274503866387c35eee8328795f1e3ba0c94bd6bda4d3f671e3",
    }},
}


# Upstream k2-fsa release archives, measured against every existing file pin.
# These are never model substitutions.
MODEL_SOURCES['cohere-transcribe-03-2026-int8']["github"] = {'url': 'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-cohere-transcribe-14-lang-int8-2026-04-01.tar.bz2',
 'sha256': 'bd582588d50685a795dcd2807ab77e11361b8312d96c53884682def45ab4206d',
 'size': 1699791751,
 'directory': 'sherpa-onnx-cohere-transcribe-14-lang-int8-2026-04-01',
 'member_count': 16,
 'unpacked_size': 2889366679}
MODEL_SOURCES['nemo-parakeet-tdt-0.6b-v2']["github"] = {'url': 'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8.tar.bz2',
 'sha256': '157c157bc51155e03e37d2466522a3a737dd9c72bb25f36eb18912964161e1ad',
 'size': 482468385,
 'directory': 'sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8',
 'member_count': 7,
 'unpacked_size': 661428477}
MODEL_SOURCES['nemo-parakeet-tdt-0.6b-v3']["github"] = {'url': 'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2',
 'sha256': '5793d0fd397c5778d2cf2126994d58e9d56b1be7c04d13c7a15bb1b4eafb16bf',
 'size': 487170055,
 'directory': 'sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8',
 'member_count': 10,
 'unpacked_size': 671239000}
MODEL_SOURCES['qwen3-asr-0.6b-int8']["github"] = {'url': 'https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25.tar.bz2',
 'sha256': '393f8a14e2f5fb96746aaab342997a40641001fbd5bf9592a080a8329178ee96',
 'size': 878702423,
 'directory': 'sherpa-onnx-qwen3-asr-0.6B-int8-2026-03-25',
 'member_count': 27,
 'unpacked_size': 1000089677}


# Nemotron 3 Diarization (Sortformer, up to eight speakers), the GGUF NVIDIA
# publishes for NeMo-Speech.cpp in the model repository itself. Not gated.
# Reviewed for redistribution; re-review if the pin changes.
MODEL_SOURCES["nemotron-3-diarization-q8"] = {
    "repo": "nvidia/Nemotron-3-Diarization",
    "revision": "f667ed73aee57d40cc39428eb768b4fd87a0a29e",
    "files": {
        "Nemotron-3-Diarization.q8_0.gguf": {
            "size": 107012128,
            "sha256": "08456d9e22cd9a323c0364d98375f3746d6e68507ebb705cd46438c534c7a3a1"},
    },
}

# Meeting-notes Nemotron 3 Diarization for Mac: FluidInference's CoreML
# conversion of nvidia/Nemotron-3-Diarization (OpenMDW-1.1), run by FluidAudio
# in the native Mac helper. Only the `offline` preset bundle and the silence
# embedding are fetched; local paths mirror the repository layout. No GitHub
# backup route. Keep the revision at or after 1cff1a5 (earlier revisions came
# from an evaluation-licence preview). Reviewed for redistribution;
# re-review if the pin changes.
MODEL_SOURCES["nemotron-3-diarization-coreml-offline"] = {
    "repo": "FluidInference/nemotron-3-diarization-coreml",
    "revision": "25a90f97f254428d4b30374b76af9c74fdee8327",
    "files": {
        "learnable_sil_emb.bin": {
            "size": 2048, "sha256": "d4417b3c0eabdf7c47032fac2b5b5a7ee83d819a6ddda8fd8eaf74e2b5cc4ac7"},
        "monolithic/v2/Nemotron3Diarizer_offline.mlmodelc/analytics/coremldata.bin": {
            "size": 243, "sha256": "491594df92282a4f2cef65e96d236e210a5c4627063e37e822ec858aaaad416d"},
        "monolithic/v2/Nemotron3Diarizer_offline.mlmodelc/coremldata.bin": {
            "size": 758, "sha256": "8b790c919c65744648c17290a26d3371e0e55db655310e7f8445080757b0bf08"},
        "monolithic/v2/Nemotron3Diarizer_offline.mlmodelc/model.mil": {
            "size": 505274, "sha256": "ea5673d9e9ec785e7c8fb628acd82f9f86214c46b6584eaacdb6faddcb3f0277"},
        "monolithic/v2/Nemotron3Diarizer_offline.mlmodelc/weights/weight.bin": {
            "size": 198654080, "sha256": "bab76e5f190d0e4a4e174e7fcb1e9beea58c6b2be56e665e2cac8fba6d10f7f1"},
    },
}


# Cohere Transcribe 2 files quantized with a fault that lowers accuracy in some
# languages and dictations. Never edit these: `model_quality_update` uses them to
# recognize an install that needs the corrected files.
SUPERSEDED_STT_FILES = {
    "cohere-transcribe-2-nano-int8": {
        "alignment_head.onnx": {
            "size": 53811311,
            "sha256": "7fa78acacceb734596b73bc552d3a251e81235e5eea2005caebb29fc14a7fe22"},
        "alignment_tokenizer.json": {
            "size": 1639617,
            "sha256": "f8cc0473d6eddf38289a2084c3a12bbf211911ff95819fe5f3ee43c113bb1587"},
        "decoder.int8.onnx": {
            "size": 142881678,
            "sha256": "cf785640072c2648af73c4759af1e4eb6145d4453ac29bd0eaf0c29b90974181"},
        "encoder.int8.onnx": {
            "size": 498042376,
            "sha256": "ba5cc589edaa651884a5ebfd20434bfbea590d6bfb690717fb9e132b9cffefec"},
        "preprocessor.onnx": {
            "size": 1192392,
            "sha256": "f6697a6ba5b9da705ca5c1ccef65e3fd2fb103314a4312b7cc0d437bb78dd362"},
        "tokens.txt": {
            "size": 223816,
            "sha256": "bedf00e8209e227e3567f11b6cf86be3c555676abf96434f2f3113e6a1238b9b"},
    },
    "cohere-transcribe-2-int8": {
        "alignment_head.onnx": {
            "size": 84983919,
            "sha256": "f03aa68205981629e865ee80a17d09b956e3646ba117bea25721906e1c9715a1"},
        "alignment_tokenizer.json": {
            "size": 1639617,
            "sha256": "f8cc0473d6eddf38289a2084c3a12bbf211911ff95819fe5f3ee43c113bb1587"},
        "decoder.int8.onnx": {
            "size": 202440629,
            "sha256": "30560c89fa6b082ec13d0766f338673f2e98d9cc6cbfccd565f4e7ff6f619812"},
        "encoder.int8.onnx": {
            "size": 8856587,
            "sha256": "a697be530dc5ecf6d08863788169f2385aaa723ced6c6126571e3dcb99371888"},
        "encoder.int8.onnx.data": {
            "size": 2705631232,
            "sha256": "3b26529bb15f0bb94c6e039bdaf8238c0e93b8d736ba2c200888292397e5bcc0"},
        "preprocessor.onnx": {
            "size": 1192392,
            "sha256": "f6697a6ba5b9da705ca5c1ccef65e3fd2fb103314a4312b7cc0d437bb78dd362"},
        "tokens.txt": {
            "size": 223816,
            "sha256": "bedf00e8209e227e3567f11b6cf86be3c555676abf96434f2f3113e6a1238b9b"},
    },
}

# The first published exports (2026-12-08) had the same fault and the same sizes,
# except for this file. Later builds added the alignment files beside it without
# replacing it, so an install can hold either encoder.
SUPERSEDED_STT_EARLIER_SIZES = {
    "cohere-transcribe-2-nano-int8": {"encoder.int8.onnx": 498042132},
    "cohere-transcribe-2-int8": {"encoder.int8.onnx": 8856343},
}


# Cohere Transcribe 2 and 2 Nano: Lanreal's ONNX INT8 export of the official
# Apache-2.0 CohereLabs weights (scripts/export_cohere_transcribe_onnx.py).
# File pins come from each upload folder's build-receipt.json. An artifact
# enters MODEL_SOURCES only once its Hugging Face repo and immutable revision
# are filled in; until then the app reports it as not yet downloadable.
COHERE_TRANSCRIBE_2_SOURCES = {
    "cohere-transcribe-2-nano-int8": {
        "repo": "whisperstream/cohere-transcribe-2-nano-int8",
        "revision": "7f020ff42551775b1d74c4eb1b621177fde52790",
        "files": {
            "alignment_head.onnx": {
                "size": 53811311,
                "sha256": "7fa78acacceb734596b73bc552d3a251e81235e5eea2005caebb29fc14a7fe22"},
            "alignment_tokenizer.json": {
                "size": 1639617,
                "sha256": "f8cc0473d6eddf38289a2084c3a12bbf211911ff95819fe5f3ee43c113bb1587"},
            "decoder.int8.onnx": {
                "size": 152231047,
                "sha256": "d84eac911e7b8dfca722ad380c5518503394430de207decec11849077bab82c5"},
            "encoder.int8.onnx": {
                "size": 956241,
                "sha256": "f0deef47fc29e9a4d898e3d160b91c4ba20b636e527fd107d106e1a2a09a7f5b"},
            "encoder.int8.onnx.data": {
                "size": 537008128,
                "sha256": "326e22aea5242255844481cb01387d113edd91e9ea34702b5dbbf8a44e8e8e0c"},
            "preprocessor.onnx": {
                "size": 1192392,
                "sha256": "f6697a6ba5b9da705ca5c1ccef65e3fd2fb103314a4312b7cc0d437bb78dd362"},
            "tokens.txt": {
                "size": 223816,
                "sha256": "bedf00e8209e227e3567f11b6cf86be3c555676abf96434f2f3113e6a1238b9b"},
        },
    },
    "cohere-transcribe-2-int8": {
        "repo": "whisperstream/cohere-transcribe-2-int8",
        "revision": "10604d257fa2731826759a8365f5acc8b0ff51bf",
        "files": {
            "alignment_head.onnx": {
                "size": 84983919,
                "sha256": "f03aa68205981629e865ee80a17d09b956e3646ba117bea25721906e1c9715a1"},
            "alignment_tokenizer.json": {
                "size": 1639617,
                "sha256": "f8cc0473d6eddf38289a2084c3a12bbf211911ff95819fe5f3ee43c113bb1587"},
            "decoder.int8.onnx": {
                "size": 218470177,
                "sha256": "abe9dbfbca87540175bc45c1bbac4dc5ad59c913a8186c225869cb24913492e5"},
            "encoder.int8.onnx": {
                "size": 2049716,
                "sha256": "dee8565df1f8e472e301b199d491f3ec432e99a5b3daa9a3845fddb1184e5032"},
            "encoder.int8.onnx.data": {
                "size": 2924816384,
                "sha256": "1fc37a41ffcc8066db2286dcc037ddea1898e24fff991e7218e037dcd2c32b3d"},
            "preprocessor.onnx": {
                "size": 1192392,
                "sha256": "f6697a6ba5b9da705ca5c1ccef65e3fd2fb103314a4312b7cc0d437bb78dd362"},
            "tokens.txt": {
                "size": 223816,
                "sha256": "bedf00e8209e227e3567f11b6cf86be3c555676abf96434f2f3113e6a1238b9b"},
        },
    },
}
for _artifact, _source in COHERE_TRANSCRIBE_2_SOURCES.items():
    if _source["repo"] and _source["revision"] and _source["files"]:
        MODEL_SOURCES[_artifact] = _source
