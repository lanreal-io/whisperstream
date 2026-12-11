from __future__ import annotations

from pathlib import Path

from whisperstream.stt_worker_process import (
    SttWorkerProcess,
    source_worker_command,
)


REPO_ROOT = Path(__file__).resolve().parents[1]


def test_source_qwen_worker_negotiates_capabilities(
    tmp_path: Path,
) -> None:
    process = SttWorkerProcess(
        source_worker_command(REPO_ROOT),
        backend="qwen",
        diagnostic_dir=tmp_path,
        cwd=REPO_ROOT,
    )
    negotiated = process.start(timeout=20)
    worker_pid = process.pid
    try:
        assert worker_pid is not None
        assert negotiated["engine_id"] == "qwen"
        assert negotiated["capabilities"] == {
            "preview": {"metadata": "text", "nonblocking_admission": True},
            "language_hint": {"dynamic_updates": True},
        }
        assert process.request(
            "set_language_hint",
            body={"language": "Japanese"},
            timeout=5,
        ) == {"updated": True, "loaded": False}
    finally:
        report = process.shutdown(timeout=5)
    assert report is not None and report.expected is True
