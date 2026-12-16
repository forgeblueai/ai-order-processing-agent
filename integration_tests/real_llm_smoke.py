import pytest

from app.ai.ollama_provider import OllamaStructuredCompletionProvider
from app.ai.provider import LLMOrderExtractor
from app.schemas.order import OrderProcessRequest
from app.services.order_service import process_order


PAYLOAD = OrderProcessRequest(
    subject="Order Request - ABC Trading",
    body="Please send 50 F-200. Confirm availability and pricing.",
)


class _MemoizedProvider:
    """Reuse one real model completion across provider and application checks."""

    def __init__(self, provider: OllamaStructuredCompletionProvider) -> None:
        self._provider = provider
        self._completion: dict | None = None

    def complete(self, *, system_prompt: str, user_text: str) -> dict:
        if self._completion is None:
            self._completion = self._provider.complete(
                system_prompt=system_prompt,
                user_text=user_text,
            )
        return self._completion


@pytest.fixture(scope="module")
def real_qwen_extractor() -> LLMOrderExtractor:
    """Use one real Qwen response so repeat calls cannot introduce sampling drift."""
    provider = _MemoizedProvider(OllamaStructuredCompletionProvider.from_env())
    return LLMOrderExtractor(provider)


def test_real_qwen_provider_contract_diagnostic(
    real_qwen_extractor: LLMOrderExtractor,
) -> None:
    """Expose only provider exception type/message in CI; never HTTP responses."""
    try:
        extraction = real_qwen_extractor.extract(PAYLOAD)
    except Exception as exc:
        message = str(exc).replace("\\n", " ")[:500]
        pytest.fail(f"real LLM provider contract failed: {type(exc).__name__}: {message}")

    assert extraction.items, "real LLM returned no extracted items"


def test_real_qwen_extracts_order_through_application_boundary(
    real_qwen_extractor: LLMOrderExtractor,
) -> None:
    # The provider fixture returns the exact completion checked by the diagnostic
    # test above; process_order still exercises the full extractor/evidence path.
    result = process_order(PAYLOAD, extractor=real_qwen_extractor)

    assert all(issue.type != "extraction_provider_unavailable" for issue in result.issues)
    assert len(result.items) == 1
    assert result.items[0].sku == "F-200"
    assert result.items[0].quantity == 50
    # Price must come from the trusted inventory service, never the model.
    assert result.items[0].unit_price == 120.0
    assert result.subtotal == 6000.0
