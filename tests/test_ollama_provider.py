import json

import httpx
import pytest

from app.ai.ollama_provider import OllamaResponseTooLargeError, OllamaStructuredCompletionProvider
from app.schemas.extraction import ExtractionResult


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_ollama_provider_is_local_keyless_tool_free_and_schema_constrained() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://127.0.0.1:11434/api/chat"
        assert request.headers["accept-encoding"] == "identity"
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["model"] == "qwen3:8b"
        assert body["stream"] is False
        assert body["think"] is False
        assert body["options"]["temperature"] == 0
        assert body["format"] == ExtractionResult.model_json_schema()
        assert body["format"]["title"] == "ExtractionResult"
        assert set(body["format"]["required"]) == {"intent", "confidence"}
        assert "tools" not in body
        assert body["messages"][0]["role"] == "system"
        assert body["messages"][1]["role"] == "user"
        result = {
            "intent": "order_request", "customer_name": None, "contact_name": None,
            "items": [{"product_reference": "F-200", "description": None, "quantity": 50, "confidence": 0.95}],
            "requested_delivery_date": None, "notes": None,
            "requires_clarification": False, "confidence": 0.95,
        }
        response_body = json.dumps(
            {"message": {"content": json.dumps(result)}}
        ).encode("utf-8")
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            stream=_ChunkedStream(response_body),
        )

    provider = OllamaStructuredCompletionProvider(client=_client(handler))
    result = provider.complete(system_prompt="system", user_text="50 F-200")
    assert result["items"][0]["quantity"] == 50


def test_ollama_provider_fails_closed_when_local_runtime_is_unavailable() -> None:
    provider = OllamaStructuredCompletionProvider(
        client=_client(lambda request: httpx.Response(503, json={"error": "unavailable"}))
    )
    with pytest.raises(httpx.HTTPStatusError):
        provider.complete(system_prompt="system", user_text="50 F-200")


class _ChunkedStream(httpx.SyncByteStream):
    def __init__(self, content: bytes) -> None:
        self._content = content

    def __iter__(self):
        midpoint = len(self._content) // 2
        yield self._content[:midpoint]
        yield self._content[midpoint:]

    def close(self) -> None:
        pass


def _oversized_completion_body() -> bytes:
    # The inner content remains valid JSON while the HTTP response exceeds 1 MiB.
    content = "{}" + (" " * (1024 * 1024))
    return json.dumps({"message": {"content": content}}).encode("utf-8")


def test_ollama_provider_rejects_gzip_response_before_content_decoding() -> None:
    import gzip

    body = json.dumps({"message": {"content": "{}"}}).encode("utf-8")
    compressed_body = gzip.compress(body)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
            },
            content=compressed_body,
        )

    provider = OllamaStructuredCompletionProvider(client=_client(handler))

    with pytest.raises(RuntimeError, match="Content-Encoding"):
        provider.complete(system_prompt="system", user_text="50 F-200")


def test_ollama_provider_rejects_stacked_content_encodings() -> None:
    import gzip

    body = json.dumps({"message": {"content": "{}"}}).encode("utf-8")
    compressed_body = gzip.compress(gzip.compress(body))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={
                "Content-Type": "application/json",
                "Content-Encoding": "gzip, gzip",
            },
            content=compressed_body,
        )

    provider = OllamaStructuredCompletionProvider(client=_client(handler))

    with pytest.raises(RuntimeError, match="Content-Encoding"):
        provider.complete(system_prompt="system", user_text="50 F-200")


def test_ollama_provider_rejects_response_above_limit_from_content_length() -> None:
    body = _oversized_completion_body()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            content=body,
        )

    provider = OllamaStructuredCompletionProvider(client=_client(handler))

    with pytest.raises(RuntimeError, match="response size"):
        provider.complete(system_prompt="system", user_text="50 F-200")


def test_ollama_provider_rejects_chunked_response_above_limit_without_content_length() -> None:
    body = _oversized_completion_body()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"Content-Type": "application/json"},
            stream=_ChunkedStream(body),
        )

    provider = OllamaStructuredCompletionProvider(client=_client(handler))

    with pytest.raises(RuntimeError, match="response size"):
        provider.complete(system_prompt="system", user_text="50 F-200")


def test_ollama_provider_rejects_invalid_content_length() -> None:
    body = json.dumps({"message": {"content": "{}"}}).encode("utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={
                "Content-Type": "application/json",
                "Content-Length": "not-a-number",
            },
            stream=_ChunkedStream(body),
        )

    provider = OllamaStructuredCompletionProvider(client=_client(handler))

    with pytest.raises(RuntimeError, match="Content-Length"):
        provider.complete(system_prompt="system", user_text="50 F-200")



class _TrackingStream(httpx.SyncByteStream):
    def __init__(self, content: bytes) -> None:
        self.content = content
        self.started = False
        self.closed = False

    def __iter__(self):
        self.started = True
        midpoint = len(self.content) // 2
        yield self.content[:midpoint]
        yield self.content[midpoint:]

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    ("headers", "message"),
    [
        (
            [
                ("Content-Encoding", "identity"),
                ("Content-Encoding", "gzip"),
            ],
            "Content-Encoding",
        ),
        (
            {"Content-Encoding": ", ".join(["gzip"] * 128)},
            "Content-Encoding",
        ),
        (
            [
                ("Content-Length", "2"),
                ("Content-Length", "2"),
            ],
            "Content-Length",
        ),
        (
            {"Content-Length": "9" * 5000},
            "response size",
        ),
    ],
)
def test_ollama_provider_rejects_unsafe_headers_before_consuming_body(
    headers, message: str
) -> None:
    stream = _TrackingStream(b'{"message":{"content":"{}"}}')
    provider = OllamaStructuredCompletionProvider(
        client=_client(
            lambda request: httpx.Response(
                200,
                headers=headers,
                stream=stream,
            )
        )
    )

    with pytest.raises(RuntimeError, match=message):
        provider.complete(system_prompt="system", user_text="50 F-200")

    assert stream.started is False
    assert stream.closed is True


def _completion_body_exact_size(size: int) -> bytes:
    base = json.dumps({"message": {"content": "{}"}}).encode("utf-8")
    padding_size = size - len(base)
    assert padding_size >= 0
    body = json.dumps(
        {"message": {"content": "{}" + (" " * padding_size)}}
    ).encode("utf-8")
    assert len(body) == size
    return body


def test_ollama_provider_accepts_response_at_exact_one_mib_limit() -> None:
    from app.ai.ollama_provider import MAX_OLLAMA_RESPONSE_BYTES

    body = _completion_body_exact_size(MAX_OLLAMA_RESPONSE_BYTES)
    provider = OllamaStructuredCompletionProvider(
        client=_client(
            lambda request: httpx.Response(
                200,
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": str(MAX_OLLAMA_RESPONSE_BYTES),
                },
                stream=_ChunkedStream(body),
            )
        )
    )

    assert provider.complete(system_prompt="system", user_text="50 F-200") == {}


def test_ollama_provider_rejects_response_one_byte_above_limit() -> None:
    from app.ai.ollama_provider import MAX_OLLAMA_RESPONSE_BYTES

    body = _completion_body_exact_size(MAX_OLLAMA_RESPONSE_BYTES + 1)
    provider = OllamaStructuredCompletionProvider(
        client=_client(
            lambda request: httpx.Response(
                200,
                headers={"Content-Type": "application/json"},
                stream=_ChunkedStream(body),
            )
        )
    )

    with pytest.raises(OllamaResponseTooLargeError, match="response size"):
        provider.complete(system_prompt="system", user_text="50 F-200")
