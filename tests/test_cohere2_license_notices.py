"""Keep the Cohere Transcribe 2 notices in step with the generator and the exports."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import generate_licenses as licenses


def test_transcribe2_notices_name_the_exact_upstream_revisions():
    text, rows = licenses.TxtBuilder(), licenses.Rows()
    licenses._section7_bundled(text, rows)
    output = text.text()
    start = output.index("Component : Cohere Transcribe 2 (INT8 ONNX")
    end = output.index("Component : Gemma 4 E2B Instruct")
    notice = output[start:end]
    assert "CohereLabs/cohere-transcribe-2.0\n" in notice
    assert "Revision  : 48365bd792a8542f8a833ee468c261106a9dc80d" in notice
    assert "CohereLabs/cohere-transcribe-2.0-nano" in notice
    assert "Revision  : 5c711e69110b7a9759876fe2e1ad4d831ab7bdc8" in notice
    # ONNX exports, the adapted word timing code and the Mac Core ML conversions
    assert notice.count("Modification notice:") == 5
    flat = " ".join(notice.split())
    assert flat.count("8-bit block quantization of MatMul weights (one scale per 32 weights)") == 2
    assert flat.count("word timestamp and word boundary heads as a separate FP32 graph") == 2
    assert "Revision : 4d3c8dcf9064055d92f5ff36b6b5e25706cb79c0" in flat
    names = {row[1] for row in rows.all_rows() if row[3] == "Apache-2.0"}
    assert {"Cohere Transcribe 2", "Cohere Transcribe 2 Nano"} <= names
    for path in (licenses.OUT_TXT, licenses.OUT_STAGED):
        committed = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        assert committed[committed.index("Component : Cohere Transcribe 2 (INT8 ONNX"):
                         committed.index("Component : Gemma 4 E2B Instruct")] == notice


def test_mac_coreml_notices_match_the_pinned_lifecycle_assets():
    from whisperstream.macos_model_lifecycle import COHERE2_NANO_NATIVE_ASSET, COHERE2_NATIVE_ASSET

    text, rows = licenses.TxtBuilder(), licenses.Rows()
    licenses._section7_bundled(text, rows)
    output = text.text()
    for asset in (COHERE2_NATIVE_ASSET, COHERE2_NANO_NATIVE_ASSET):
        assert f"Source    : https://huggingface.co/{asset.repository}\nRevision  : {asset.revision}\n" in output
        # Every top-level file or folder the lifecycle pins is named.
        for top in {item.path.split("/", 1)[0] for item in asset.inventory}:
            suffix = "/" if top.endswith(".mlmodelc") else ""
            assert f"{asset.source_prefix}{top}{suffix}" in output
    names = {row[1] for row in rows.all_rows() if row[3] == "Apache-2.0"}
    assert {"Cohere Transcribe 2 (Core ML)", "Cohere Transcribe 2 Nano (Core ML)"} <= names
