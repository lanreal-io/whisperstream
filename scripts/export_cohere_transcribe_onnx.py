#!/usr/bin/env python3
"""Export Cohere Transcribe 2 / 2 Nano to Whisperstream's three-graph ONNX INT8 layout.

Source: the official Apache-2.0 weights `CohereLabs/cohere-transcribe-2.0[-nano]` at a pinned
revision. The method follows the public Masterx/cohere-transcribe-2.0-ONNX exporter (Apache-2.0):
hoisted cross-attention K/V and plain MatMul/Softmax attention. This file is Lanreal's own
implementation and contract.

Runtime contract (batch 1, CPU, ONNX Runtime >= 1.23):

  preprocessor.onnx
    in : waveform (1, L) f32, 16 kHz mono
    out: features (1, T, 128) f32   pre-emphasis, STFT power, slaney log-mel, per-utterance norm
         feature_length (1,) i64    valid frames (L // 160); frames past it are zeros
  encoder.int8.onnx
    in : features, feature_length
    out: cross_k, cross_v (layers, 1, heads, S, head_dim) f32
         cross_bias (1, 1, 1, S) f32   additive key mask for padded encoder frames (0 = attend)
         ctc_states, boundary_states (1, S, hidden) f32   outputs of the encoder blocks the alignment
                                    heads read (before the final norm)
  alignment_head.onnx  (FP32, as upstream keeps it)
    in : ctc_states, boundary_states, features, feature_length
    out: ctc_log_probs (1, S, 14965) f32     log-softmax of the word timestamp (CTC) head, 80 ms frames;
                                             the last class is the blank
         boundary_scores (1, T, 2) f32        log-sigmoid word-start / word-end scores, 10 ms frames
  alignment_tokenizer.json  the CTC head's vocabulary, copied unchanged from the upstream revision
  decoder.int8.onnx
    in : input_ids (1, n) i64, past_k, past_v (layers, 1, kv_heads, P, head_dim) f32,
         cross_k, cross_v, cross_bias
    out: logits (1, vocab) f32 for the LAST position, present_k, present_v (P + n)
  tokens.txt  "<piece> <id>" per line (sentencepiece pieces; <0xNN> byte-fallback tokens)

Positions are derived in-graph from P, so the caller only threads the KV tensors.
Word times follow CohereAsrV2Processor.align_word_timestamps: CTC forced alignment of the transcript's
labels on the 80 ms frames, refined to 10 ms with the boundary scores.
Prompt: [▁, <|startofcontext|>, <|startoftranscript|>, <|pnc|>, <|clean|>|<|verbatim|>, <|lang|>];
decode greedily until <|endoftext|>.

Requirements (not part of the app environment): torch, transformers with `cohere_asr_v2`
(main branch as of 2026-12), onnx, onnxruntime, soundfile, huggingface_hub; torchaudio for the
`validate` stage's reference word times.

Usage:
  python export_cohere_transcribe_onnx.py nano  <out_dir> [--revision SHA] [--stage all|pre|enc|dec|align|quant|package|validate]
  python export_cohere_transcribe_onnx.py large <out_dir> ...
`quant` writes 8-bit MatMulNBits graphs with one scale per 32 weights. Do not go back to
`quantize_dynamic`: its single activation scale loses accuracy outside English and around
silence, and its weights can overflow on CPUs without VNNI.
`package` also writes LICENSE (Apache 2.0), NOTICE and a model-card README. `--card-notes`
adds a Markdown file with the evaluation results and version history to the README.
Peak memory: FP32 export of the 2B encoder needs ~17 GB (RAM + page file).
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import platform
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn

MODELS = {
    "nano": ("CohereLabs/cohere-transcribe-2.0-nano", "5c711e69110b7a9759876fe2e1ad4d831ab7bdc8"),
    "large": ("CohereLabs/cohere-transcribe-2.0", "48365bd792a8542f8a833ee468c261106a9dc80d"),
}
OPSET = 17
MASK_NEG = -1.0e4
SAMPLE_RATE, N_FFT, WIN, HOP, N_MELS = 16000, 512, 400, 160, 128
PREEMPH, LOG_GUARD, NORM_EPS = 0.97, 2.0**-24, 1e-5


# ---------------------------------------------------------------------------- preprocessor
def slaney_mel(n_freqs: int) -> np.ndarray:
    """Slaney-scale, slaney-normalized mel filters, (n_mels, n_freqs); matches librosa/transformers."""
    def hz_to_mel(f):
        f = np.asarray(f, dtype=np.float64)
        mel = f / (200.0 / 3)
        log_t = f >= 1000.0
        return np.where(log_t, 15.0 + np.log(np.maximum(f, 1e-10) / 1000.0) / (np.log(6.4) / 27.0), mel)

    def mel_to_hz(m):
        m = np.asarray(m, dtype=np.float64)
        f = m * (200.0 / 3)
        log_t = m >= 15.0
        return np.where(log_t, 1000.0 * np.exp((np.log(6.4) / 27.0) * (m - 15.0)), f)

    fft_freqs = np.linspace(0, SAMPLE_RATE / 2, n_freqs)
    mel_pts = mel_to_hz(np.linspace(hz_to_mel(0.0), hz_to_mel(SAMPLE_RATE / 2), N_MELS + 2))
    fdiff = np.diff(mel_pts)
    ramps = mel_pts[:, None] - fft_freqs[None, :]
    lower = -ramps[:-2] / fdiff[:-1, None]
    upper = ramps[2:] / fdiff[1:, None]
    weights = np.maximum(0, np.minimum(lower, upper))
    weights *= (2.0 / (mel_pts[2:N_MELS + 2] - mel_pts[:N_MELS]))[:, None]
    return weights.astype(np.float32)


class Preprocessor(nn.Module):
    def __init__(self, mel: np.ndarray):
        super().__init__()
        n = torch.arange(WIN, dtype=torch.float64)
        window = 0.5 - 0.5 * torch.cos(2 * math.pi * n / (WIN - 1))  # hann, periodic=False
        left = (N_FFT - WIN) // 2
        win = torch.zeros(N_FFT, dtype=torch.float64)
        win[left:left + WIN] = window
        k = torch.arange(N_FFT // 2 + 1, dtype=torch.float64)[:, None]
        t = torch.arange(N_FFT, dtype=torch.float64)[None, :]
        ang = 2 * math.pi * k * t / N_FFT
        self.register_buffer("cos_k", (torch.cos(ang) * win)[:, None, :].float())
        self.register_buffer("sin_k", (-torch.sin(ang) * win)[:, None, :].float())
        self.register_buffer("mel", torch.from_numpy(mel))

    def forward(self, waveform):
        x = torch.cat([waveform[:, :1], waveform[:, 1:] - PREEMPH * waveform[:, :-1]], dim=1)
        # Derive the sample count from the tensor itself: torch.tensor(x.shape[1]) would be
        # frozen into a constant by the tracer.
        samples = torch.ones_like(x[0], dtype=torch.int64).sum(0, keepdim=True)
        length = torch.div(samples, HOP, rounding_mode="floor")
        x = nn.functional.pad(x[:, None, :], (N_FFT // 2, N_FFT // 2))
        re = nn.functional.conv1d(x, self.cos_k, stride=HOP)
        im = nn.functional.conv1d(x, self.sin_k, stride=HOP)
        power = re * re + im * im                                  # (1, F, T)
        logmel = torch.log(torch.matmul(self.mel, power) + LOG_GUARD).transpose(1, 2)  # (1, T, M)
        frames = torch.arange(logmel.shape[1])[None, :, None]
        mask = (frames < length).to(logmel.dtype)
        n = length.to(logmel.dtype)
        mean = (logmel * mask).sum(1, keepdim=True) / n
        var = (((logmel - mean) * mask) ** 2).sum(1, keepdim=True) / (n - 1)
        feats = (logmel - mean) / (torch.sqrt(var) + NORM_EPS) * mask
        return feats, length


# ---------------------------------------------------------------------------- encoder / decoder
class Encoder(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.enc = model.model.encoder
        self.proj = model.model.multi_modal_projector
        self.cross = nn.ModuleList([layer.encoder_attn for layer in model.model.decoder.layers])
        head = model.config.alignment_head_config
        self.ctc_layer, self.boundary_layer = head.word_timestamp_layer, head.word_boundary_layer

    def forward(self, features, feature_length):
        frames = torch.arange(features.shape[1])[None]
        h = self.enc.subsampler(features, frames < feature_length[:, None])
        pos = torch.arange(h.shape[1])[None]
        out_len = feature_length
        for _ in range(self.enc.subsampler.num_layers):
            out_len = torch.div(out_len - 1, 2, rounding_mode="floor") + 1
        valid = pos < out_len[:, None]
        bias = ((~valid).to(h.dtype) * MASK_NEG)[:, None, None, :]
        pe = self.enc.rotary_emb(h, pos)
        states = {}
        for index, layer in enumerate(self.enc.layers):
            h = layer(h, attention_mask=bias, conv_mask=valid[:, None, None, :], position_embeddings=pe)
            if index in (self.ctc_layer, self.boundary_layer):
                states[index] = h
        e = self.proj(self.enc.out_norm(h))
        ks, vs = [], []
        for ca in self.cross:
            shape = (1, -1, ca.k_proj.out_features // ca.head_dim, ca.head_dim)
            ks.append(ca.k_norm(ca.k_proj(e).view(shape)).transpose(1, 2))
            vs.append(ca.v_proj(e).view(shape).transpose(1, 2))
        return torch.stack(ks), torch.stack(vs), bias, states[self.ctc_layer], states[self.boundary_layer]


class AlignmentHead(nn.Module):
    """Upstream CohereAsrV2AlignmentHead with the processor's log-softmax / log-sigmoid folded in.

    The masked GroupNorm is written out (torch.masked does not export); with one group it normalizes
    over all channels and the valid frames, as upstream.
    """

    def __init__(self, model):
        super().__init__()
        head = model.alignment_head
        self.ctc = head.word_timestamp_head[str(head.config.word_timestamp_layer)]
        self.projector = head.projector
        self.blocks = head.word_boundary_head.blocks
        self.classifier = head.word_boundary_head.classifier

    @staticmethod
    def _masked_norm(norm, x, mask):
        count = mask.sum()
        mean = (x * mask).sum() / count
        var = (((x - mean) * mask) ** 2).sum() / count
        x = (x - mean) / torch.sqrt(var + norm.eps)
        return (x * norm.weight.view(1, -1, 1) + norm.bias.view(1, -1, 1)) * mask

    def forward(self, ctc_states, boundary_states, features, feature_length):
        ctc_log_probs = torch.log_softmax(self.ctc(ctc_states), dim=-1)
        frames = torch.arange(features.shape[1])[None]
        mask = (frames < feature_length[:, None]).to(features.dtype)            # (1, T)
        h = self.projector(boundary_states, features)                           # (1, H, T)
        channel_mask = mask[:, None, :].expand_as(h)
        for block in self.blocks:
            residual = h
            h = self._masked_norm(block.norm, h, channel_mask)
            h = block.pointwise_conv(block.activation(block.conv(h)))
            h = residual + h
        boundary = self.classifier(h).transpose(1, 2) * mask[..., None]
        return ctc_log_probs, nn.functional.logsigmoid(boundary)


class Decoder(nn.Module):
    def __init__(self, model):
        super().__init__()
        self.dec = model.model.decoder
        self.proj_out = model.proj_out

    def forward(self, input_ids, past_k, past_v, cross_k, cross_v, cross_bias):
        from transformers.models.cohere_asr_v2 import modeling_cohere_asr_v2 as M

        x = self.dec.embed_tokens(input_ids)
        seq, past_len = input_ids.shape[1], past_k.shape[3]
        position_ids = (torch.arange(seq) + past_len)[None]
        cos, sin = self.dec.rotary_emb(x, position_ids)
        cols = torch.arange(past_len + seq)[None, :]
        rows = torch.arange(seq)[:, None] + past_len
        causal = ((cols > rows).to(x.dtype) * MASK_NEG)[None, None]
        pk, pv = [], []
        for i, layer in enumerate(self.dec.layers):
            sa, ca = layer.self_attn, layer.encoder_attn
            hd = sa.head_dim
            h = layer.input_layernorm(x)
            q = sa.q_norm(sa.q_proj(h).view(1, seq, -1, hd)).transpose(1, 2)
            k = sa.k_norm(sa.k_proj(h).view(1, seq, -1, hd)).transpose(1, 2)
            v = sa.v_proj(h).view(1, seq, -1, hd).transpose(1, 2)
            q, k = M.apply_rotary_pos_emb(q, k, cos, sin)
            k = torch.cat([past_k[i], k], dim=2)
            v = torch.cat([past_v[i], v], dim=2)
            pk.append(k)
            pv.append(v)
            kk = M.repeat_kv(k, sa.num_key_value_groups)
            vv = M.repeat_kv(v, sa.num_key_value_groups)
            w = torch.softmax(torch.matmul(q, kk.transpose(2, 3)) * sa.scaling + causal, dim=-1)
            x = x + sa.o_proj(torch.matmul(w, vv).transpose(1, 2).reshape(1, seq, -1))
            h = layer.post_attention_layernorm(x)
            q = ca.q_norm(ca.q_proj(h).view(1, seq, -1, hd)).transpose(1, 2)
            w = torch.softmax(torch.matmul(q, cross_k[i].transpose(2, 3)) * ca.scaling + cross_bias, dim=-1)
            x = x + ca.o_proj(torch.matmul(w, cross_v[i]).transpose(1, 2).reshape(1, seq, -1))
            x = x + layer.mlp(layer.final_layernorm(x))
        logits = self.proj_out(self.dec.norm(x[:, -1]))
        return logits, torch.stack(pk), torch.stack(pv)


# ---------------------------------------------------------------------------- helpers
def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            h.update(block)
    return h.hexdigest()


def resave(path: Path, external: bool) -> None:
    import onnx

    m = onnx.load(str(path), load_external_data=True)
    for stale in path.parent.glob(path.stem + "*"):
        if stale != path:
            stale.unlink()
    for stale in path.parent.iterdir():  # torch writes per-tensor sidecars next to the graph
        if stale.suffix == "" or stale.name.startswith("onnx__") or stale.name.startswith("_"):
            if stale.is_file():
                stale.unlink()
    if external:
        onnx.save(m, str(path), save_as_external_data=True, all_tensors_to_one_file=True,
                  location=path.name + ".data", convert_attribute=False)
    else:
        onnx.save(m, str(path))


def load_model(repo: str, revision: str):
    from transformers import AutoModelForSpeechSeq2Seq

    model = AutoModelForSpeechSeq2Seq.from_pretrained(
        repo, revision=revision, dtype=torch.float32, attn_implementation="eager", low_cpu_mem_usage=True)
    model.eval()
    return model


def write_tokens(repo: str, revision: str, out: Path) -> None:
    from huggingface_hub import hf_hub_download

    tok = json.loads(Path(hf_hub_download(repo, "tokenizer.json", revision=revision)).read_text(encoding="utf-8"))
    vocab = tok["model"]["vocab"]
    rows = sorted(vocab.items(), key=lambda kv: kv[1])
    assert [i for _, i in rows] == list(range(len(rows))), "vocab ids must be dense"
    assert all(" " not in p and "\n" not in p for p, _ in rows), "pieces must not contain whitespace"
    (out / "tokens.txt").write_text("".join(f"{p} {i}\n" for p, i in rows), encoding="utf-8")


# ---------------------------------------------------------------------------- stages
def stage_pre(out: Path) -> None:
    pre = Preprocessor(slaney_mel(N_FFT // 2 + 1)).eval()
    with torch.no_grad():
        torch.onnx.export(pre, (torch.randn(1, 32000),), str(out / "preprocessor.onnx"), dynamo=False,
                          opset_version=OPSET, input_names=["waveform"],
                          output_names=["features", "feature_length"],
                          dynamic_axes={"waveform": {1: "samples"}, "features": {1: "frames"}})
    resave(out / "preprocessor.onnx", external=False)


def stage_enc(model, out: Path) -> None:
    with torch.no_grad():
        feats = torch.randn(1, 500, N_MELS)
        torch.onnx.export(Encoder(model), (feats, torch.tensor([499])), str(out / "encoder.fp32.onnx"),
                          dynamo=False, opset_version=OPSET, do_constant_folding=True,
                          input_names=["features", "feature_length"],
                          output_names=["cross_k", "cross_v", "cross_bias", "ctc_states", "boundary_states"],
                          dynamic_axes={"features": {1: "frames"}, "cross_k": {3: "enc"},
                                        "cross_v": {3: "enc"}, "cross_bias": {3: "enc"},
                                        "ctc_states": {1: "enc"}, "boundary_states": {1: "enc"}})
    resave(out / "encoder.fp32.onnx", external=True)


def stage_dec(model, out: Path) -> None:
    dc = model.config.decoder_config
    n, hd = dc.num_hidden_layers, dc.head_dim
    s_enc, seq, past = 63, 6, 3
    args = (torch.randint(0, dc.vocab_size, (1, seq)),
            torch.randn(n, 1, dc.num_key_value_heads, past, hd),
            torch.randn(n, 1, dc.num_key_value_heads, past, hd),
            torch.randn(n, 1, dc.num_attention_heads, s_enc, hd),
            torch.randn(n, 1, dc.num_attention_heads, s_enc, hd),
            torch.zeros(1, 1, 1, s_enc))
    with torch.no_grad():
        torch.onnx.export(Decoder(model), args, str(out / "decoder.fp32.onnx"), dynamo=False,
                          opset_version=OPSET, do_constant_folding=True,
                          input_names=["input_ids", "past_k", "past_v", "cross_k", "cross_v", "cross_bias"],
                          output_names=["logits", "present_k", "present_v"],
                          dynamic_axes={"input_ids": {1: "seq"}, "past_k": {3: "past"}, "past_v": {3: "past"},
                                        "cross_k": {3: "enc"}, "cross_v": {3: "enc"},
                                        "cross_bias": {3: "enc"}, "present_k": {3: "total"},
                                        "present_v": {3: "total"}})
    resave(out / "decoder.fp32.onnx", external=True)


def stage_align(model, out: Path) -> None:
    """The alignment heads as one FP32 graph (upstream keeps them in FP32)."""
    hidden = model.config.encoder_config.hidden_size
    with torch.no_grad():
        frames = 499
        enc = -(-frames // 8)
        args = (torch.randn(1, enc, hidden), torch.randn(1, enc, hidden), torch.randn(1, frames, N_MELS),
                torch.tensor([frames]))
        torch.onnx.export(AlignmentHead(model), args, str(out / "alignment_head.onnx"), dynamo=False,
                          opset_version=OPSET, do_constant_folding=True,
                          input_names=["ctc_states", "boundary_states", "features", "feature_length"],
                          output_names=["ctc_log_probs", "boundary_scores"],
                          dynamic_axes={"ctc_states": {1: "enc"}, "boundary_states": {1: "enc"},
                                        "features": {1: "frames"}, "ctc_log_probs": {1: "enc"},
                                        "boundary_scores": {1: "frames"}})
    resave(out / "alignment_head.onnx", external=False)


def copy_alignment_tokenizer(repo: str, revision: str, out: Path) -> None:
    """The CTC head's vocabulary, unchanged from the upstream revision."""
    from huggingface_hub import hf_hub_download

    shutil.copyfile(hf_hub_download(repo, "alignment_tokenizer/tokenizer.json", revision=revision),
                    out / "alignment_tokenizer.json")


BLOCK_SIZE = 32


def stage_quant(out: Path) -> None:
    import onnx
    from onnxruntime.quantization.matmul_nbits_quantizer import MatMulNBitsQuantizer

    for name in ("encoder", "decoder"):
        dst = out / f"{name}.int8.onnx"
        for stale in out.glob(f"{name}.int8.onnx*"):
            stale.unlink()
        # accuracy_level 4 keeps activations in INT8 too, scaled per block.
        quantizer = MatMulNBitsQuantizer(str(out / f"{name}.fp32.onnx"), bits=8, block_size=BLOCK_SIZE,
                                         is_symmetric=True, accuracy_level=4, op_types_to_quantize=("MatMul",))
        quantizer.process()
        onnx.save(quantizer.model.model, str(dst), save_as_external_data=name == "encoder",
                  all_tensors_to_one_file=True, location=f"{dst.name}.data", convert_attribute=False)
        size = sum(p.stat().st_size for p in out.glob(f"{name}.int8.onnx*"))
        print(f"quantized {name}: {size / 1e6:.0f} MB", flush=True)
        del quantizer
        gc.collect()
    # Read back by the package stage so the receipt names the scheme.
    quant = {"op": "MatMulNBits", "bits": 8, "block_size": BLOCK_SIZE, "symmetric": True, "accuracy_level": 4}
    (out / "quant.json").write_text(json.dumps(quant) + "\n", encoding="utf-8")


def stage_package(kind: str, repo: str, revision: str, out: Path, upload: Path,
                  card_notes: Path | None = None) -> None:
    import onnx
    import onnxruntime
    import transformers

    upload.mkdir(parents=True, exist_ok=True)
    keep = ["preprocessor.onnx", "encoder.int8.onnx", "encoder.int8.onnx.data",
            "decoder.int8.onnx", "decoder.int8.onnx.data", "tokens.txt",
            "alignment_head.onnx", "alignment_tokenizer.json"]
    for name in keep:
        if (out / name).exists():
            shutil.copyfile(out / name, upload / name)
    files = {p.name: {"size": p.stat().st_size, "sha256": sha256(p)}
             for p in sorted(upload.iterdir()) if p.name in keep}
    quant = json.loads((out / "quant.json").read_text(encoding="utf-8"))
    receipt = {
        "artifact": upload.name,
        "source": {"repo": repo, "revision": revision, "license": "Apache-2.0"},
        "exporter": "scripts/export_cohere_transcribe_onnx.py (Whisperstream)",
        "method_reference": "https://huggingface.co/Masterx/cohere-transcribe-2.0-ONNX (Apache-2.0)",
        "changes": ["ONNX conversion (opset 17)", "mel preprocessor as an ONNX graph",
                    "cross-attention K/V hoisted into the encoder", "stacked self-attention KV cache",
                    f"8-bit block quantization of MatMul weights (MatMulNBits, {quant['block_size']} weights per scale)",
                    "encoder also outputs the states of the two blocks the alignment heads read",
                    "word timestamp and word boundary heads as a separate FP32 graph, with the "
                    "processor's log-softmax and log-sigmoid folded in",
                    "alignment_tokenizer.json copied unchanged from the source revision"],
        "quantization": {"method": "onnxruntime.quantization.matmul_nbits_quantizer", **quant},
        "tools": {"python": platform.python_version(), "torch": torch.__version__,
                  "transformers": transformers.__version__, "onnx": onnx.__version__,
                  "onnxruntime": onnxruntime.__version__},
        "built_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "files": files,
    }
    (upload / "build-receipt.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    notes = card_notes.read_text(encoding="utf-8").strip() + "\n\n" if card_notes else ""
    write_release_texts(kind, repo, revision, upload, receipt, notes)
    print(json.dumps(files, indent=2))


LANGUAGES = ["ar", "de", "el", "en", "es", "fr", "it", "ja", "ko", "nl", "pl", "pt", "vi", "zh"]
TITLES = {"nano": "Cohere Transcribe 2 Nano", "large": "Cohere Transcribe 2"}


def write_release_texts(kind: str, repo: str, revision: str, upload: Path, receipt: dict, notes: str = "") -> None:
    """LICENSE, NOTICE and README for the Hugging Face upload (Apache 2.0 section 4)."""
    license_text = Path(__file__).resolve().parent / "license-texts" / "apache-2.0.txt"
    shutil.copyfile(license_text, upload / "LICENSE")
    changes = "\n".join(f"  - {change}" for change in receipt["changes"])
    method = receipt["method_reference"].split(" ")[0]
    notice = f"""{TITLES[kind]}, ONNX INT8 export for Whisperstream

This folder contains a modified form of {repo}
(revision {revision}), Copyright Cohere Labs, licensed under the
Apache License, Version 2.0. See LICENSE.

Lanreal made these changes to the original weights:
{changes}

The conversion method follows the Apache-2.0 exporter published at
{method}; no files from that repository are included here.
build-receipt.json records the tool versions, the quantization settings and
the SHA-256 of every file.
"""
    (upload / "NOTICE").write_text(notice, encoding="utf-8")
    files = "\n".join(
        f"| `{name}` | {meta['size']:,} | `{meta['sha256']}` |" for name, meta in receipt["files"].items()
    )
    languages = "\n".join(f"- {code}" for code in LANGUAGES)
    readme = f"""---
license: apache-2.0
base_model: {repo}
pipeline_tag: automatic-speech-recognition
library_name: onnxruntime
language:
{languages}
tags:
- onnx
- int8
- whisperstream
---

# {TITLES[kind]} (ONNX, INT8)

An ONNX Runtime export of [{repo}](https://huggingface.co/{repo}) at revision
`{revision}`, made for the Whisperstream dictation app. It runs on CPU with
ONNX Runtime. MatMul weights are quantized to 8 bits in blocks of
{receipt["quantization"]["block_size"]}, each with its own scale (`MatMulNBits`).

{notes}## Files

| File | Bytes | SHA-256 |
| --- | ---: | --- |
{files}

`build-receipt.json` records the source revision, tool versions and quantization
settings.

## Graphs

- `preprocessor.onnx`: 16 kHz mono waveform `(1, L)` to log-mel `features (1, T, 128)`
  and `feature_length`.
- `encoder.int8.onnx`: features to stacked cross-attention `cross_k` and `cross_v`, plus
  an additive `cross_bias` mask, and `ctc_states` / `boundary_states`, the outputs of the
  encoder blocks the alignment heads read.
- `decoder.int8.onnx`: one decoding step with an explicit self-attention KV cache. Returns
  logits for the last position and the updated cache.
- `tokens.txt`: one `<piece> <id>` pair per line, with `<0xNN>` byte-fallback pieces.
- `alignment_head.onnx` (FP32): the word timestamp (CTC) head's log-probabilities over 80 ms
  frames (last class = blank) and the word boundary head's log-sigmoid start/end scores over
  10 ms frames.
- `alignment_tokenizer.json`: the CTC head's vocabulary, unchanged from the source revision.

Word times follow `CohereAsrV2Processor.align_word_timestamps` in transformers: force-align the
transcript's CTC labels on the 80 ms frames, then refine each word's start and end to 10 ms
with the boundary scores.

Prompt the decoder with `▁ <|startofcontext|> <|startoftranscript|> <|pnc|>`, then
`<|clean|>` or `<|verbatim|>`, then the language token such as `<|en|>`, and decode
greedily until `<|endoftext|>`.

## License

Apache License 2.0, the same license as the original model. See `LICENSE` and `NOTICE`.
"""
    (upload / "README.md").write_text(readme, encoding="utf-8")


# ---------------------------------------------------------------------------- validation
class OrtCohere:
    def __init__(self, folder: Path, threads: int = 4):
        import onnxruntime as ort

        def sess(name):
            o = ort.SessionOptions()
            o.intra_op_num_threads, o.inter_op_num_threads = threads, 1
            return ort.InferenceSession(str(folder / name), o, providers=["CPUExecutionProvider"])

        self.pre, self.enc, self.dec = sess("preprocessor.onnx"), sess("encoder.int8.onnx"), sess("decoder.int8.onnx")
        shape = self.dec.get_inputs()[1].shape
        self.kv = (shape[0], 1, shape[2], 0, shape[4])
        self.vocab = {}
        for line in (folder / "tokens.txt").read_text(encoding="utf-8").splitlines():
            piece, _, idx = line.rpartition(" ")
            self.vocab[int(idx)] = piece
        self.ids = {p: i for i, p in self.vocab.items()}

    def ids_for(self, mode: str, lang: str):
        return [self.ids[p] for p in ("▁", "<|startofcontext|>", "<|startoftranscript|>", "<|pnc|>",
                                       f"<|{mode}|>", f"<|{lang}|>")]

    def detok(self, out):
        data = bytearray()
        for i in out:
            p = self.vocab[i]
            if p.startswith("<0x") and p.endswith(">") and len(p) == 6:
                data.append(int(p[3:5], 16))
            elif not p.startswith("<"):
                data += p.replace("▁", " ").encode("utf-8")
        return data.decode("utf-8", errors="replace").strip()

    def transcribe(self, audio: np.ndarray, mode="verbatim", lang="en", max_new=448):
        f, n = self.pre.run(None, {"waveform": audio.astype(np.float32)[None]})
        ck, cv, bias = self.enc.run(["cross_k", "cross_v", "cross_bias"], {"features": f, "feature_length": n})
        pk = pv = np.zeros(self.kv, np.float32)
        ids, out = self.ids_for(mode, lang), []
        for _ in range(max_new):
            logits, pk, pv = self.dec.run(None, {"input_ids": np.array([ids], np.int64), "past_k": pk,
                                                 "past_v": pv, "cross_k": ck, "cross_v": cv, "cross_bias": bias})
            t = int(logits[0].argmax())
            if t == self.ids["<|endoftext|>"]:
                break
            out.append(t)
            ids = [t]
        return self.detok(out)


def stage_validate(repo: str, revision: str, upload: Path, clips: list[Path]) -> None:
    """Compare features, transcripts and word times with the transformers FP32 reference.

    Word times use the app's own runtime (``whisperstream.cohere2_onnx`` and
    ``cohere2_alignment``) on the ONNX transcript, against the processor's
    ``align_word_timestamps`` of the same text on FP32 alignment logits.
    """
    import soundfile as sf
    from transformers import AutoProcessor

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
    from whisperstream.cohere2_onnx import Cohere2Recognizer

    proc = AutoProcessor.from_pretrained(repo, revision=revision)
    proc.feature_extractor.dither = 0.0
    ort_model = OrtCohere(upload)
    model = load_model(repo, revision)
    recognizer = Cohere2Recognizer(upload, threads=8)
    report = []
    for clip in clips:
        audio, sr = sf.read(clip, dtype="float32")
        if audio.ndim > 1:
            audio = audio.mean(1)
        assert sr == SAMPLE_RATE, clip
        audio = audio[: SAMPLE_RATE * 30]
        inputs = proc.apply_transcription_request(audio, language="en", transcript_mode="verbatim",
                                                  sampling_rate=SAMPLE_RATE, return_tensors="pt")
        ref_feats = inputs["input_features"].numpy()
        f, _ = ort_model.pre.run(None, {"waveform": audio[None]})
        t = min(ref_feats.shape[1], f.shape[1])
        feat_err = float(np.abs(ref_feats[:, :t] - f[:, :t]).max())
        with torch.no_grad():
            gen = model.generate(**inputs, max_new_tokens=448, return_alignment_logits=True)
        ref = proc.decode(gen.sequences, skip_special_tokens=True,
                          audio_chunk_index=inputs["audio_chunk_index"])[0].strip()
        got = ort_model.transcribe(audio, "verbatim")
        entry = {"clip": clip.name, "feature_max_abs_err": feat_err, "reference_fp32": ref,
                 "onnx_int8": got, "match": ref == got}
        if recognizer.supports_word_times:
            text, words = recognizer.transcribe_timed(audio, language="en", mode="verbatim", align=True)
            ref_words = proc.align_word_timestamps(text, gen.alignment_logits, inputs["attention_mask"], "en")
            ours = [span for span in (words.times if words else ()) if span is not None]
            theirs = [chunk["timestamp"] for chunk in ref_words["chunks"]]
            starts = [abs(a[0] - b[0]) for a, b in zip(ours, theirs)]
            ends = [abs(a[1] - b[1]) for a, b in zip(ours, theirs)]
            entry["word_times"] = {
                "words": len(text.split()), "timed": len(ours), "reference_timed": len(theirs),
                "start_max_abs_s": max(starts, default=0.0), "end_max_abs_s": max(ends, default=0.0),
                "starts_within_50ms": sum(d <= 0.05 for d in starts),
            }
        report.append(entry)
        timing = entry.get("word_times", {})
        print(f"{clip.name}: feat_err={feat_err:.2e} match={ref == got} "
              f"timed={timing.get('timed')}/{timing.get('words')} "
              f"start_max={timing.get('start_max_abs_s', 0):.3f}s", flush=True)
    # Transcripts of local test audio stay out of the upload folder.
    (upload.parent / f"{upload.name}.validation.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=sorted(MODELS))
    ap.add_argument("work", type=Path, help="working folder for FP32 intermediates")
    ap.add_argument("--upload", type=Path, help="folder for upload-ready files")
    ap.add_argument("--revision")
    ap.add_argument("--stage", default="all")
    ap.add_argument("--clips", nargs="*", type=Path, default=[])
    ap.add_argument("--card-notes", type=Path, help="Markdown added to the model card (results, versions)")
    a = ap.parse_args()
    repo, revision = MODELS[a.kind]
    revision = a.revision or revision
    a.work.mkdir(parents=True, exist_ok=True)
    upload = a.upload or a.work / "upload"
    stages = ["pre", "enc", "dec", "align", "quant", "package"] if a.stage == "all" else a.stage.split(",")
    if "pre" in stages:
        stage_pre(a.work)
        write_tokens(repo, revision, a.work)
        print("preprocessor + tokens", flush=True)
    if {"enc", "dec", "align"} & set(stages):
        model = load_model(repo, revision)
        if "align" in stages:
            stage_align(model, a.work)
            copy_alignment_tokenizer(repo, revision, a.work)
            print("alignment head + tokenizer", flush=True)
        if "dec" in stages:
            stage_dec(model, a.work)
            print("decoder exported", flush=True)
        if "enc" in stages:
            stage_enc(model, a.work)
            print("encoder exported", flush=True)
        del model
        gc.collect()
    if "quant" in stages:
        stage_quant(a.work)
    if "package" in stages:
        stage_package(a.kind, repo, revision, a.work, upload, a.card_notes)
    if "validate" in stages:
        stage_validate(repo, revision, upload, a.clips)
    return 0


if __name__ == "__main__":
    sys.exit(main())
