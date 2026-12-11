"""Write test/vectors/sdk_wire_vectors.json with the Muse Gadgets SDK's OWN Python code.

The SDK ships a JSON vector for the Noise handshake (esp32/tests/vectors/
device_handshake_transcript_v1.json) but none for the envelope, framing and
transport layers. This script makes them from the SDK's reference modules
(linux/src/musegadget/noise/*), so the JS port is checked byte for byte
against the SDK rather than against itself.

Run with the SDK venv:
  PYTHONPATH=<sdk>/linux/src <venv>/bin/python test/gen_sdk_vectors.py
"""

from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path

from musegadget.link_client import encode_message
from musegadget.noise import framing
from musegadget.noise.envelope import (
    ApplicationRequest, ApplicationResponse, BodyChunk, Header, Reset, ResetCode, ServiceFrame,
    ServiceRequest, ServiceResponse, ServiceType, encode_service_frame, encode_service_request,
    encode_service_response,
)
from musegadget.noise.framing import encode_noise_frames
from musegadget.noise.noise_xx import CipherState
from musegadget.noise.transport import NoiseTransport, encode_response_envelope

OUT = Path(__file__).resolve().parent / "vectors" / "sdk_wire_vectors.json"


def data(n: int, seed: int = 0) -> bytes:
    return bytes((i * 7 + seed) % 251 for i in range(n))


def hx(b: bytes) -> str:
    return b.hex()


def frame_json(frame: ServiceFrame) -> dict:
    """The frame's fields, as the JS test builds the same frame."""
    v = frame.value
    out = {"stream_id": frame.stream_id, "kind": frame.kind}
    if frame.kind == "request":
        out["value"] = {"verb": v.verb, "path": v.path, "headers": [[h.key, h.value] for h in v.headers],
                        "body_hex": hx(v.body), "end_body": v.end_body}
    elif frame.kind == "response":
        out["value"] = {"status": v.status, "headers": [[h.key, h.value] for h in v.headers],
                        "body_hex": hx(v.body), "end_body": v.end_body}
    elif frame.kind == "body_chunk":
        out["value"] = {"data_hex": hx(v.data), "end_body": v.end_body}
    elif frame.kind == "reset":
        out["value"] = {"code": int(v.code), "reason": v.reason}
    return out


FRAMES = [
    ServiceFrame.request(1, ApplicationRequest("POST", "/api/gadget/control", [], b"", False)),
    ServiceFrame.request(2, ApplicationRequest(
        "POST", "/chat/stream",
        [Header("Content-Type", "application/json"), Header("x-request-id", "00000000-0000-4000-8000-000000000000"),
         Header("x-app-id", "musegadget")],
        json.dumps({"message": "こんにちは", "output_modality": "voice", "device_id": "gadget-abcdef",
                    "device": "mcu-wearable"}).encode(), True)),
    ServiceFrame.request(300, ApplicationRequest("GET", "/api/voice/tts-stream?message_id=r%201", [Header("Accept", "audio/mpeg")], b"", True)),
    ServiceFrame.response(1, ApplicationResponse(200, [], b"", False)),
    ServiceFrame.response(2, ApplicationResponse(200, [Header("content-type", "application/json")],
                                                 b'{"message_id":"u1","session_id":"main"}', True)),
    ServiceFrame.response(7, ApplicationResponse(404, [], b"", True)),
    ServiceFrame.response(8, ApplicationResponse(-1, [Header("", "only-value"), Header("only-key", "")], b"\x00", False)),
    ServiceFrame.body_chunk(1, BodyChunk(encode_message({"type": "req", "id": "x", "method": "link.register"}), False)),
    ServiceFrame.body_chunk(5, BodyChunk(b"", True)),
    ServiceFrame.body_chunk(2 ** 40, BodyChunk(data(300), False)),
    ServiceFrame.reset(3, Reset(ResetCode.CANCELLED, "consumer closed")),
    ServiceFrame.reset(4, Reset(ResetCode.CODE_UNSPECIFIED, "")),
    ServiceFrame.reset(9, Reset(ResetCode.SERVICE_UNAVAILABLE, "ü")),
    ServiceFrame(stream_id=0),
    ServiceFrame(stream_id=-5),
]


def envelope_cases() -> list:
    cases = []
    for frame in FRAMES:
        encoded = encode_service_frame(frame)
        cases.append({
            "frame": frame_json(frame),
            "service_frame_hex": hx(encoded),
            "service_request_daemon_hex": hx(encode_service_request(ServiceRequest(ServiceType.SERVICE_DAEMON, encoded))),
            "service_request_gadget_hex": hx(encode_service_request(ServiceRequest(ServiceType.SERVICE_GADGET, encoded))),
            "service_response_hex": hx(encode_service_response(ServiceResponse(encoded))),
        })
    return cases


def framing_cases() -> list:
    cases = []
    for size, chunk_id in [(0, 1), (1, -1), (100, 0x0123456789ABCDEF), (65489, -(2 ** 63)),
                           (65490, 2 ** 63 - 1), (140000, 42)]:
        frames = encode_noise_frames(data(size, size % 13), chunk_id=chunk_id)
        case = {"size": size, "seed": size % 13, "chunk_id": str(chunk_id), "count": len(frames),
                "sha256": [hashlib.sha256(f).hexdigest() for f in frames]}
        if size <= 100:
            case["frames_hex"] = [hx(f) for f in frames]
        cases.append(case)
    return cases


class _Ids:
    def __init__(self, start: int) -> None:
        self.n = start

    def __call__(self) -> int:
        self.n += 1
        return self.n


def transport_case() -> dict:
    """A fixed-key session: what the device sends, and what the VM sends back."""
    k_send, k_recv = bytes(range(32)), bytes(range(32, 64))
    ids = _Ids(1000)
    framing._random_int64 = ids  # encode_noise_frames(chunk_id=None) draws from here

    send, recv = CipherState(), CipherState()
    send.initialize_key(k_send)
    recv.initialize_key(k_recv)
    t = NoiseTransport(send, recv)

    register = {"type": "req", "id": "11111111-2222-4333-8444-555555555555", "method": "link.register",
                "params": {"node_id": "gadget-abcdef", "commands_v2": {}}}
    chat = json.dumps({"message": "テスト", "output_modality": "voice", "device_id": "gadget-abcdef",
                       "device": "mcu-wearable"}).encode()
    big = data(70000, 3)
    steps = []

    def rec(op: dict, frames) -> None:
        frames = frames.frames if hasattr(frames, "frames") else frames
        op["ciphertext_sha256"] = [hashlib.sha256(f).hexdigest() for f in frames]
        if sum(len(f) for f in frames) < 4096:
            op["ciphertext_hex"] = [hx(f) for f in frames]
        steps.append(op)

    rec({"op": "start_stream", "verb": "POST", "path": "/api/gadget/control", "service": "gadget", "headers": []},
        t.start_stream_request("POST", "/api/gadget/control", service="gadget"))
    rec({"op": "body_chunk", "stream_id": 1, "service": "gadget", "data_hex": hx(encode_message(register)), "end_body": False},
        t.encrypt_body_chunk(1, encode_message(register), service="gadget"))
    hdrs = [["Content-Type", "application/json"], ["x-request-id", "rid-1"], ["x-app-id", "musegadget"]]
    rec({"op": "request", "verb": "POST", "path": "/chat/stream", "service": "daemon", "headers": hdrs, "body_hex": hx(chat)},
        t.encrypt_http_request("POST", "/chat/stream", chat, headers=[Header(*h) for h in hdrs]))
    rec({"op": "request", "verb": "POST", "path": "/chat/stream", "service": "daemon", "headers": [], "body_hex": hx(big)},
        t.encrypt_http_request("POST", "/chat/stream", big))
    rec({"op": "reset", "stream_id": 3, "service": "daemon", "reason": "consumer closed", "code": 1},
        t.encrypt_reset(3, reason="consumer closed"))

    # VM -> device, encrypted with the device's receive key.
    vm = CipherState()
    vm.initialize_key(k_recv)
    replies = [
        ServiceFrame.response(1, ApplicationResponse(200, [], b"", False)),
        ServiceFrame.body_chunk(1, BodyChunk(encode_message({"id": register["id"], "ok": True}), False)),
        ServiceFrame.response(3, ApplicationResponse(200, [Header("content-type", "application/json")],
                                                     b'{"message_id":"u1","session_id":"main"}', True)),
        ServiceFrame.response(4, ApplicationResponse(200, [], data(70000, 9), False)),
        ServiceFrame.reset(4, Reset(ResetCode.CANCELLED, "bye")),
    ]
    inbound = []
    for i, frame in enumerate(replies):
        chunks = encode_noise_frames(encode_response_envelope(frame), chunk_id=-(i + 1))
        cts = [vm.encrypt_with_ad(b"", c) for c in chunks]
        inbound.append({"frame": frame_json(frame) if frame.kind != "response" or len(frame.value.body) < 4096 else
                        {**frame_json(ServiceFrame.response(frame.stream_id, ApplicationResponse(frame.value.status))),
                         "body_sha256": hashlib.sha256(frame.value.body).hexdigest(),
                         "body_len": len(frame.value.body)},
                        "ciphertext_hex": [hx(c) for c in cts]})
    return {"k_send_hex": hx(k_send), "k_recv_hex": hx(k_recv), "first_chunk_id": 1001,
            "big_body_seed": 3, "big_body_len": len(big), "steps": steps, "inbound": inbound}


def control_messages() -> list:
    out = []
    for msg in [{"method": "link.result", "id": "inv-1", "ok": False, "error": "x"},
                {"type": "req", "id": "a", "method": "link.register", "params": {"name": "é"}}]:
        out.append({"message": msg, "encoded_hex": hx(encode_message(msg))})
    return out


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "about": "Generated by test/gen_sdk_vectors.py from the Muse Gadgets SDK's Python reference "
                 "(Apache-2.0, Meta). Synthetic data only.",
        "data_rule": "data(n, seed)[i] = (i*7 + seed) % 251",
        "envelope": envelope_cases(),
        "framing": framing_cases(),
        "transport": transport_case(),
        "control_messages": control_messages(),
    }
    OUT.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    struct  # noqa: B018 (kept for readers: encode_message is <I + JSON)
    main()
