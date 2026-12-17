import json
import os
from typing import Any

import httpx

from app.schemas.extraction import ExtractionResult


DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
DEFAULT_OLLAMA_MODEL = "qwen3:8b"
MAX_OLLAMA_RESPONSE_BYTES = 1024 * 1024


class OllamaResponseError(RuntimeError):
    """Raised when the Ollama endpoint returns an unsafe or invalid response."""


class OllamaResponseTooLargeError(OllamaResponseError):
    """Raised when an Ollama response exceeds the configured byte limit."""


class OllamaStructuredCompletionProvider:
    """Zero-cost local provider. It exposes no tools and requires no API key."""

    def __init__(
        self,
        *,
        base_url: str = DEFAULT_OLLAMA_URL,
        model: str = DEFAULT_OLLAMA_MODEL,
        client: httpx.Client | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._client = client or httpx.Client(timeout=60.0)

    @classmethod
    def from_env(cls) -> "OllamaStructuredCompletionProvider":
        return cls(
            base_url=os.environ.get("OLLAMA_URL", DEFAULT_OLLAMA_URL),
            model=os.environ.get("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL),
        )

    def complete(self, *, system_prompt: str, user_text: str) -> dict[str, Any]:
        with self._client.stream(
            "POST",
            f"{self._base_url}/api/chat",
            headers={"Accept-Encoding": "identity"},
            follow_redirects=False,
            json={
                "model": self._model,
                "stream": False,
                # Structured extraction needs final schema output and stable sampling.
                "think": False,
                "format": ExtractionResult.model_json_schema(),
                "options": {"temperature": 0},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_text},
                ],
            },
        ) as response:
            response.raise_for_status()

            # Never invoke HTTPX's content decoders for an untrusted provider response.
            content_encoding_values = response.headers.get_list("content-encoding")
            if any(
                encoding.strip().lower() != "identity"
                for value in content_encoding_values
                for encoding in value.split(",")
            ):
                raise OllamaResponseError("Unsupported Ollama Content-Encoding")

            content_lengths = response.headers.get_list("content-length")
            if len(content_lengths) > 1:
                raise OllamaResponseError("Invalid Ollama Content-Length")

            if content_lengths:
                raw_content_length = content_lengths[0].strip()
                if not raw_content_length.isascii() or not raw_content_length.isdecimal():
                    raise OllamaResponseError("Invalid Ollama Content-Length")
                # Strip leading zeroes before comparing so a very long but
                # valid decimal header cannot trigger Python's int digit limit.
                normalized_length = raw_content_length.lstrip("0") or "0"
                maximum_length = str(MAX_OLLAMA_RESPONSE_BYTES)
                if (
                    len(normalized_length) > len(maximum_length)
                    or (
                        len(normalized_length) == len(maximum_length)
                        and normalized_length > maximum_length
                    )
                ):
                    raise OllamaResponseTooLargeError(
                        "Ollama response size exceeds the configured limit"
                    )

            response_body = bytearray()
            for chunk in response.iter_raw():
                if len(response_body) + len(chunk) > MAX_OLLAMA_RESPONSE_BYTES:
                    raise OllamaResponseTooLargeError(
                        "Ollama response size exceeds the configured limit"
                    )
                response_body.extend(chunk)

        payload = json.loads(bytes(response_body))
        return json.loads(payload["message"]["content"])
