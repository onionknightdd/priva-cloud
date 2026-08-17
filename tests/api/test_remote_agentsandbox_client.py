"""The bundled remote-agent client consumes wake lifecycle on one SSE request."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "services/agent-runner/src/priva_agent_runner/bundled/skills"
    / "remote-agentsandbox/scripts/run_agentsandbox.py"
)


def _load_script():
    spec = importlib.util.spec_from_file_location("run_agentsandbox_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _SSE:
    def __init__(self, lines: list[bytes]):
        self._lines = lines

    def __iter__(self):
        return iter(self._lines)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_single_request_waits_through_sandbox_lifecycle(monkeypatch, tmp_path, capsys):
    script = _load_script()
    auth = tmp_path / "auth"
    auth.write_text("test-token", encoding="utf-8")
    monkeypatch.setattr(script, "AUTH_FILE", auth)
    monkeypatch.setattr(script, "resolve_api_url", lambda: "https://agent.example/run/stream")
    monkeypatch.setattr(script, "resolve_insecure", lambda flag: False)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--prompt", "inspect the repo"])

    calls = []
    response = _SSE([
        b"event: stream_open\n",
        b'data: {"state":"accepted"}\n',
        b"\n",
        b"event: sandbox_status\n",
        b'data: {"state":"waking","elapsed_ms":2000,"timeout_ms":60000}\n',
        b"\n",
        b"event: sandbox_status\n",
        b'data: {"state":"ready","elapsed_ms":3200}\n',
        b"\n",
        b"event: result\n",
        b'data: {"session_id":"sid-1","result":"done"}\n',
        b"\n",
    ])

    def urlopen(request, *, timeout, context):
        calls.append(request)
        return response

    monkeypatch.setattr(script.urllib.request, "urlopen", urlopen)

    assert script.main() == 0
    captured = capsys.readouterr()
    assert len(calls) == 1
    sent_headers = {key.lower(): value for key, value in calls[0].header_items()}
    assert sent_headers["accept"] == "text/event-stream"
    assert "x-priva-stream-version" not in sent_headers
    assert "x-priva-request-id" not in sent_headers
    assert json.loads(captured.out) == {"session_id": "sid-1", "result": "done"}
    assert "远端请求已接收" in captured.err
    assert "正在启动，已等待 2 秒" in captured.err
    assert "已就绪，开始执行任务" in captured.err


def test_compact_progress_is_reported_before_result(monkeypatch, tmp_path, capsys):
    script = _load_script()
    auth = tmp_path / "auth"
    auth.write_text("test-token", encoding="utf-8")
    monkeypatch.setattr(script, "AUTH_FILE", auth)
    monkeypatch.setattr(script, "resolve_api_url", lambda: "https://agent.example/run/stream")
    monkeypatch.setattr(script, "resolve_insecure", lambda flag: False)
    monkeypatch.setattr(
        sys,
        "argv",
        [str(SCRIPT), "--prompt", "/compact", "--session-id", "sid-1"],
    )

    response = _SSE([
        b"event: stream_init\n",
        b'data: {"stream_id":"sid-1"}\n',
        b"\n",
        b"event: system\n",
        b'data: {"subtype":"status","data":{"status":"compacting"}}\n',
        b"\n",
        b"event: retry_attempt\n",
        b'data: {"attempt":2,"max_attempts":3,"delay_seconds":1}\n',
        b"\n",
        b"event: system\n",
        b'data: {"subtype":"compact_boundary","data":{"compact_metadata":{"pre_tokens":4096}}}\n',
        b"\n",
        b"event: result\n",
        b'data: {"session_id":"sid-1","result":"Compacted"}\n',
        b"\n",
    ])

    monkeypatch.setattr(
        script.urllib.request,
        "urlopen",
        lambda request, *, timeout, context: response,
    )

    assert script.main() == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["result"] == "Compacted"
    started = captured.err.index("正在压缩上下文")
    retried = captured.err.index("正在重试（2/3）")
    completed = captured.err.index("压缩完成（压缩前 4096 tokens）")
    assert started < retried < completed
