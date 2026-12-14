"""Short-lived NT548 lab bridge. Only the Windows worker talks to the local 9Router."""

import asyncio
import hashlib
import hmac
import json
import os
import re
import sys
import time
import uuid

import httpx

MODEL = "cx/gpt-6-luna"
LIMIT = 200_000
COLORS = ("green", "blue")


def wire(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def allowed(body, digest):
    """Require explicit opt-in in a user message of this conversation."""
    found = False
    for msg in body.get("messages", []):
        content = msg.get("content")
        if isinstance(content, list):
            if any(item.get("type") != "text" for item in content):
                return False
            content = " ".join(item.get("text", "") for item in content)
        if msg.get("role") == "user" and isinstance(content, str):
            for code in re.findall(r"TG-[a-f0-9]{16}", content):
                if hmac.compare_digest(hashlib.sha256(code.encode()).hexdigest(), digest):
                    found = True
    return found


def prepare(body, code):
    if not allowed(body, hashlib.sha256(code.encode()).hexdigest()):
        raise ValueError("No demo marker")
    clean = {k: body[k] for k in ("messages", "tools", "tool_choice", "response_format", "parallel_tool_calls") if k in body}
    clean = json.loads(wire(clean).replace(code, ""))
    budget = body.get("max_completion_tokens") or body.get("max_tokens") or 1536
    clean.update(model=MODEL, stream=False, reasoning_effort="none", max_completion_tokens=min(2048, int(budget)))
    return clean


def sse(body):
    choice = body["choices"][0]
    message = dict(choice["message"])
    if message.get("tool_calls"):
        message["tool_calls"] = [dict(call, index=i) for i, call in enumerate(message["tool_calls"])]
    base = dict(id=body["id"], object="chat.completion.chunk", model=body["model"], created=int(time.time()))
    first = dict(base, choices=[dict(index=0, delta=message, finish_reason=None)])
    last = dict(base, choices=[dict(index=0, delta={}, finish_reason=choice.get("finish_reason") or "stop")])
    if body.get("usage"):
        last["usage"] = body["usage"]
    return "data: " + wire(first) + "\n\ndata: " + wire(last) + "\n\ndata: [DONE]\n\n"


def queues(prefix, colors):
    import boto3
    from botocore.config import Config

    if not re.fullmatch("nt548-e2e-luna-[a-z0-9]+", prefix):
        raise ValueError("Expected an isolated lab queue")
    client = boto3.client("sqs", region_name="us-east-1", config=Config(
        connect_timeout=4, read_timeout=15, retries={"max_attempts": 1}))
    urls = {c: client.get_queue_url(QueueName=prefix + "-" + c)["QueueUrl"] for c in ("ask", *colors)}
    return client, urls


def receive(client, url, seconds):
    messages = client.receive_message(QueueUrl=url, WaitTimeSeconds=seconds, MaxNumberOfMessages=1).get("Messages", [])
    if not messages:
        return None
    item = messages[0]
    # At most one attempt per delivery. Never retry an expensive inference on a timeout.
    client.delete_message(QueueUrl=url, ReceiptHandle=item["ReceiptHandle"])
    return json.loads(item["Body"])


def ask(client, urls, color, body):
    rid = uuid.uuid4().hex
    expires = int(time.time()) + 24
    payload = wire(dict(id=rid, color=color, expires=expires, body=body))
    if len(payload.encode()) > LIMIT:
        return {"error": "too large"}
    client.send_message(QueueUrl=urls["ask"], MessageBody=payload)
    while time.time() < expires:
        result = receive(client, urls[color], 3)
        if result and result.get("id") == rid:
            return result
    return {"error": "timeout"}


def response(status, text, kind="application/json"):
    return httpx.Response(status, stream=httpx.ByteStream(text.encode()), headers={"content-type": kind})


def serve():
    import uvicorn
    from scripts.model_gateway import build_app

    prefix, color, digest, until = sys.argv[2:]
    if color not in COLORS:
        raise ValueError("Unknown color")
    gate = asyncio.Lock()
    client, urls = queues(prefix, (color,))

    class DemoTransport(httpx.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            if request.url.path != "/v1/chat/completions":
                return await super().handle_async_request(request)
            body = json.loads(request.content)
            if time.time() >= int(until) or not allowed(body, digest):
                return await super().handle_async_request(request)
            if gate.locked():
                return response(429, wire({"error": "demo busy"}))
            async with gate:
                try:
                    result = await asyncio.to_thread(ask, client, urls, color, body)
                    if result.get("reply"):
                        reply = result["reply"]
                        print("Luna reply", color, result["id"][:8], flush=True)
                        if body.get("stream"):
                            return response(200, sse(reply), "text/event-stream")
                        return response(200, wire(reply))
                    print("Luna unavailable", color, flush=True)
                except Exception as exc:
                    print("Bridge error", type(exc).__name__, flush=True)
                return response(424, wire({"error": "demo unavailable"}))

    app = build_app(["http://llm-fake-v1:8000"], ["http://llm-fake-v1:8000@100", "http://llm-fake-v2:8000@0"],
                    "", transport=DemoTransport(), cooldown_s=10)
    uvicorn.run(app, host="0.0.0.0", port=30000, access_log=False)


def worker(prefix, code, until, api_key):
    client, urls = queues(prefix, COLORS)
    count = 0
    seen = set()
    with httpx.Client(trust_env=False, timeout=20.0) as local:
        print("Worker ready", flush=True)
        while time.time() < until and count < 24:
            if os.path.isfile(os.environ["NT548_STOP_FILE"]):
                break
            task = receive(client, urls["ask"], 6)
            if not task or task.get("color") not in COLORS or task.get("expires", 0) < time.time():
                continue
            rid = task.get("id", "")
            if not re.fullmatch("[a-f0-9]{32}", rid) or rid in seen:
                continue
            seen.add(rid)
            output = {"id": rid, "error": "relay"}
            try:
                model_input = prepare(task["body"], code)
                count += 1
                r = local.post("http://127.0.0.1:20128/v1/chat/completions", json=model_input,
                               headers={"Authorization": "Bearer " + api_key})
                print("Luna", count, task["color"], rid[:8], r.status_code, flush=True)
                if r.status_code == 200:
                    data = r.json()
                    if not re.fullmatch(r"(cx/)?gpt-6-luna(?:-[0-9-]+)?", data.get("model", "")):
                        raise ValueError("unexpected model")
                    choice = data["choices"][0]
                    msg = choice["message"]
                    content = {k: msg[k] for k in ("role", "content", "tool_calls") if k in msg}
                    output = dict(id=rid, reply=dict(id="chatcmpl-" + rid, model="gpt-6-luna",
                                  choices=[dict(index=0, message=content, finish_reason=choice.get("finish_reason"))],
                                  object="chat.completion", created=int(time.time()), usage=data.get("usage")))
            except Exception as exc:
                print("Local error", type(exc).__name__, flush=True)
            client.send_message(QueueUrl=urls[task["color"]], MessageBody=wire(output))


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve()
    elif sys.argv[1] == "worker":
        settings = json.loads(sys.stdin.readline())
        worker(settings["prefix"], settings["code"], settings["until"], settings["key"])
