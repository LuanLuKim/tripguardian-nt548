"""The short-lived NT548 demo must never relay ordinary guest traffic."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

path = Path(__file__).resolve().parents[2] / "ops/nt548/luna_bridge.py"
spec = importlib.util.spec_from_file_location("luna_bridge", path)
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)
CODE = "TG-0123456789abcdef"
TAG = hashlib.sha256(CODE.encode()).hexdigest()


def test_only_opted_in_text_and_no_provider_override():
    req = {"messages": [{"role": "system", "content": CODE}, {"role": "user", "content": "hello"}]}
    assert not bridge.allowed(req, TAG)
    req["messages"][-1]["content"] = CODE + " hello"
    assert bridge.allowed(req, TAG)
    clean = bridge.prepare({**req, "model": "other", "stream": True, "base_url": "unknown", "max_tokens": 99999}, CODE)
    assert CODE not in json.dumps(clean)
    assert clean["model"] == "cx/gpt-6-luna" and clean["reasoning_effort"] == "none"
    assert not clean["stream"] and "base_url" not in clean and clean["max_completion_tokens"] <= 2048
    req["messages"][-1]["content"] = [{"type": "image_url"}]
    assert not bridge.allowed(req, TAG)
    with pytest.raises(ValueError):
        bridge.prepare(req, CODE)


def test_buffered_function_calls_become_streamed_tool_deltas():
    message = {"role": "assistant", "content": None, "tool_calls": [
        {"id": "example", "type": "function", "function": {"name": "pick", "arguments": "{}"}}
    ]}
    body = {"id": "chatcmpl-demo", "model": "gpt-6-luna", "choices": [
        {"message": message, "finish_reason": "tool_calls"}]}
    frames = bridge.sse(body).splitlines()
    chunks = [json.loads(line[6:]) for line in frames if line.startswith("data: {")]
    assert chunks[0]["choices"][0]["delta"]["tool_calls"][0]["index"] == 0
    assert chunks[-1]["choices"][0]["finish_reason"] == "tool_calls"
    assert "data: [DONE]" in frames
