"""Fail-closed evidence checks for untrusted LLM-extracted order fields.

A quantity is accepted only when the source explicitly associates it with the
same product reference. Ambiguous, negated, quoted, or incomplete evidence
sends the order to human review; no field is guessed.
"""

import re

from app.schemas.extraction import ExtractionResult


_EXPLICIT_SKU_TOKEN = re.compile(
    r"(?<![\w-])([A-Za-z][A-Za-z0-9]{0,7}-[0-9]{1,6})(?![\w-])",
    flags=re.IGNORECASE,
)
_QUOTED_TEXT = re.compile(
    r'"[^"]*"|“[^”]*”|‘[^’]*’|`[^`]*`|(?<!\w)\'[^\']*\'',
    flags=re.DOTALL,
)
_NEGATION = re.compile(
    r"\b(?:not|no|never|without|neither|nor|except|avoid(?:ed|s|ing)?|skip(?:ped|s|ping)?|"
    r"exclude(?:d|s|ing)?|omit(?:ted|s|ting)?|decline(?:d|s|ing)?|"
    r"reject(?:ed|s|ing)?|cancel(?:led|ed|s|ling|ing)?|"
    r"refuse(?:d|s|ing)?|discard(?:ed|s|ing)?|[a-z]+n't)\b",
    flags=re.IGNORECASE,
)

_NEGATION_SCOPE_RESETS = re.compile(
    r"\b(?:but|however|yet)\b|\binstead\b(?!\s+of\b)"
    r"|\bthen\s+(?:(?:we|i)\s+)?(?:need|want|require|order|request|send|please\s+send|would\s+like)\b"
    r"|\band\s+(?:(?:we|i)\s+)?"
    r"(?:need|want|require|order|request|send|please\s+send|would\s+like)\b"
    r"|,\s*(?:(?:we|i)\s+)?(?:please\s+)?"
    r"(?:need|want|require|order|request|send)\b",
    flags=re.IGNORECASE,
)
_IDENTIFIER_LABEL_NO = re.compile(
    r"\b(batch|lot|invoice|purchase\s+order|po\.?|order|reference|ref|serial|"
    r"ticket|case|tracking|shipment|account|customer|page|version|date|year)\s+no\.?(?=\s*[:#-]?\s*\d)",
    flags=re.IGNORECASE,
)
_POST_REFERENCE_NEGATION = re.compile(
    r"^\s*(?:(?:(?:is|are|was|were|has|have|will\s+be|must\s+be)\s+"
    r"(?:(?:[a-z]+ly|very|really|quite|just|still|maybe)\s+){0,3}"
    r"(?:not|unneeded|unnecessary))\b"
    r"|(?:(?:isn't|aren't|wasn't|weren't|hasn't|haven't|won't\s+be|mustn't\s+be)\b)"
    r"|(?:not|never|unneeded|unnecessary)\b)",
    flags=re.IGNORECASE,
)
_NON_QUANTITY_CONTEXT = re.compile(
    r"\b(?:batch|lot|invoice|purchase\s+order|po\.?|reference|ref|serial|ticket|case|"
    r"tracking|shipment|account|customer|page|version|date|year)\s*"
    r"(?:(?:number|no\.?|#|id)\s*)?[:#-]?\s*$"
    r"|\border\s+(?:number|no\.?|#|id)\s*[:#-]?\s*$",
    flags=re.IGNORECASE,
)
_QUANTITY_BEFORE_REFERENCE = re.compile(
    r"(?<![\w.])(?P<quantity>[1-9][0-9]{0,5})\s*"
    r"(?:[x×]\s*)?(?:(?:units?|pieces?|items?)\s+of\s*)?$",
    flags=re.IGNORECASE,
)
_QUANTITY_AFTER_REFERENCE = re.compile(
    r"^\s*(?:[x×]\s*|qty\s*[:=]?\s*)"
    r"(?P<quantity>[1-9][0-9]{0,5})(?![\w.])",
    flags=re.IGNORECASE,
)
_REJECTION_QUANTITY = re.compile(
    r"(?<![\w.])[1-9][0-9]{0,5}\s*(?:units?|pieces?|items?)?\s*$",
    flags=re.IGNORECASE,
)
_POSITIVE_ORDER_DIRECTIVE_AFTER_CONTRAST = re.compile(
    r"\b(?:and|then)\s+(?:(?:we|i)\s+)?(?:(?:will|shall|can|could|should|must|may|might)\s+)?(?:please\s+)?"
    r"(?:(?:[a-z]+ly|very|really|quite|just|still|maybe|now|later)\s+){0,3}"
    r"(?:need|want|require|order|request|send|would\s+like)\b"
    r"|\bbut\s+(?:(?:we|i)\s+)?(?:(?:will|shall|can|could|should|must|may|might)\s+)?(?:please\s+)?"
    r"(?:(?:[a-z]+ly|very|really|quite|just|still|maybe|now|later)\s+){0,3}"
    r"(?:need|want|require|order|request|send|would\s+like)\b"
    r"|,\s*(?:(?:we|i)\s+)?(?:(?:will|shall|can|could|should|must|may|might)\s+)?(?:please\s+)?"
    r"(?:(?:[a-z]+ly|very|really|quite|just|still|maybe|now|later)\s+){0,3}"
    r"(?:need|want|require|order|request|send)\b",
    flags=re.IGNORECASE,
)


def _mask_unrelated_purpose_avoid(prefix: str) -> str:
    """Do not treat an unrelated 'to avoid X and [quantity]' purpose as negation.

    Preserve 'avoid' when it directly governs the quantity for the current SKU
    (for example, 'want to avoid 3 PV-10'). Only mask the purpose verb when an
    intervening conjunction separates its object from the SKU-bound quantity.
    """
    quantity = _QUANTITY_BEFORE_REFERENCE.search(prefix)
    if quantity is None:
        return prefix

    masked = list(prefix)
    for match in re.finditer(
        r"\bto\s+avoid(?:ed|s|ing)?\b",
        prefix,
        flags=re.IGNORECASE,
    ):
        if re.search(r"\band\b", prefix[match.end():quantity.start()], flags=re.IGNORECASE):
            for index in range(match.start(), match.end()):
                masked[index] = " "
    return "".join(masked)


_IDENTIFIER_ABBREVIATION_FOLLOWED_BY_NUMBER = re.compile(r"\s*[:#-]?\s*\d")
_CLAUSE_BOUNDARIES = ".!?;\n"


def _without_quoted_text(text: str) -> str:
    """Blank quoted examples while preserving offsets for later matching."""
    return _QUOTED_TEXT.sub(lambda match: " " * len(match.group(0)), text)


def _explicit_skus(text: str) -> set[str]:
    """Recognize common dash-number SKU tokens; this does not infer catalog data."""
    return {
        match.group(1).upper()
        for match in _EXPLICIT_SKU_TOKEN.finditer(text)
    }


def _mentioned_reference(text: str, reference: str) -> list[re.Match[str]]:
    pattern = rf"(?<![\w-]){re.escape(reference)}(?![\w-])"
    return list(re.finditer(pattern, text, flags=re.IGNORECASE))


def _is_identifier_abbreviation_period(text: str, position: int) -> bool:
    """A label period is non-terminal only when it introduces a numeric ID."""
    # The identifier token is at most three characters; inspecting this
    # bounded tail keeps punctuation-heavy messages linear instead of
    # rescanning the entire prefix for every period.
    prefix_tail = text[max(0, position - 4):position]
    if not re.search(r"\b(?:no|ref|qty|po)$", prefix_tail, flags=re.IGNORECASE):
        return False
    # Use the compiled pattern's pos argument instead of slicing the
    # remaining suffix for every period.
    return bool(_IDENTIFIER_ABBREVIATION_FOLLOWED_BY_NUMBER.match(text, position + 1))

def _clause_bounds(text: str, position: int) -> tuple[int, int]:
    """Return the punctuation-delimited clause containing a match."""
    start = 0
    for index, character in enumerate(text):
        if character not in _CLAUSE_BOUNDARIES:
            continue
        if character == "." and _is_identifier_abbreviation_period(text, index):
            continue
        if index < position:
            start = index + 1
            continue
        return start, index
    return start, len(text)


def _is_negated_reference(text: str, mention: re.Match[str]) -> bool:
    """Check negation in the current item's scope, not elsewhere in its clause."""
    clause_start, clause_end = _clause_bounds(text, mention.start())
    prefix = text[clause_start:mention.start()]
    # SKU text is data, not a clause connector: BUT-1 must not reset scope at "but".
    prefix_for_resets = _EXPLICIT_SKU_TOKEN.sub(
        lambda match: " " * len(match.group(0)),
        prefix,
    )
    resets = list(_NEGATION_SCOPE_RESETS.finditer(prefix_for_resets))
    # Masking preserves offsets, so reset positions still index the original prefix.
    scope_start = resets[-1].end() if resets else 0

    # "rather than" introduces an alternative, not a fresh positive order.
    # A later explicit positive directive starts a new scope and is not tainted.
    active_prefix = prefix[scope_start:]
    # "instead of X" excludes X; unlike standalone "instead", it must not
    # reset the rejection scope for the alternative SKU that follows it.
    if re.search(r"\binstead\s+of\b", active_prefix, flags=re.IGNORECASE):
        return True
    if re.search(r"\brather\s+than\b", active_prefix, flags=re.IGNORECASE):
        return True

    negation_scope = _IDENTIFIER_LABEL_NO.sub(
        lambda match: match.group(1),
        prefix[scope_start:],
    )
    # A purpose phrase such as "to avoid delays and 3 PV-10" must not reject
    # the later SKU; a direct "to avoid 3 PV-10" remains a rejection.
    negation_scope = _mask_unrelated_purpose_avoid(negation_scope)
    # SKU strings are identifiers; words such as SKIP in SKIP-5 are not verbs.
    negation_scope = _EXPLICIT_SKU_TOKEN.sub(
        lambda match: " " * len(match.group(0)),
        negation_scope,
    )
    if _NEGATION.search(negation_scope):
        return True

    # Inspect only the suffix belonging to this item. A later SKU bounds the
    # scan so another item's negation cannot invalidate the current SKU.
    suffix = text[mention.end():clause_end]
    # "to avoid X" can state an affirmative purpose, not rejection of the SKU.
    suffix = re.sub(r"\bto\s+avoid(?:ed|s|ing)?\b", " ", suffix, flags=re.IGNORECASE)
    suffix = re.sub(
        r"^\s*(?:[x×]\s*|qty\s*[:=]?\s*)[1-9][0-9]{0,5}(?![\w.])",
        "",
        suffix,
        count=1,
        flags=re.IGNORECASE,
    )
    next_reference = _EXPLICIT_SKU_TOKEN.search(suffix)
    if next_reference is not None:
        item_suffix = suffix[:next_reference.start()]
        contrast = re.search(
            r"\b(?:but|however|yet|except|instead)\b",
            item_suffix,
            flags=re.IGNORECASE,
        )
        if contrast is not None:
            after_contrast = item_suffix[contrast.end():]
            refers_to_same_item = re.search(
                r"\b(?:it|this|that|those|these|same)\b",
                after_contrast,
                flags=re.IGNORECASE,
            )
            quantity_for_next_item = _QUANTITY_BEFORE_REFERENCE.search(item_suffix)
            # A quantity-bearing rejection can precede a separate positive
            # order directive for the next SKU, e.g. "do not need 2 units,
            # and order 3 PV-10". Do not discard that rejection just because
            # the later item has its own quantity.
            positive_directive = _POSITIVE_ORDER_DIRECTIVE_AFTER_CONTRAST.search(
                after_contrast
            )
            quantity_bearing_rejection = False
            if positive_directive is not None:
                rejected_segment = after_contrast[:positive_directive.start()].rstrip(
                    " ,;"
                )
                later_order_segment = after_contrast[positive_directive.end():]
                quantity_bearing_rejection = (
                    _NEGATION.search(rejected_segment) is not None
                    and _REJECTION_QUANTITY.search(rejected_segment) is not None
                    and _QUANTITY_BEFORE_REFERENCE.search(later_order_segment) is not None
                )
            # Truncate only when a quantity is syntactically bound to the next
            # SKU and there is no same-item rejection before a later positive
            # directive. Referential language such as "those" also keeps the
            # rejection attached to the current SKU.
            if (
                quantity_for_next_item is not None
                and refers_to_same_item is None
                and not quantity_bearing_rejection
            ):
                item_suffix = item_suffix[:contrast.start()]
        suffix = item_suffix
    # Without a later SKU, a post-contrast rejection still belongs to this item.
    return bool(_NEGATION.search(suffix) or _POST_REFERENCE_NEGATION.match(suffix))


def _quantity_near_reference(text: str, reference: str, quantity: int) -> bool:
    """Require one unambiguous, positive quantity directly bound to every mention.

    Accepted forms include ``2 F-200``, ``2 units of F-200``, and
    ``F-200 x 2``. Proximity elsewhere in the sentence is not evidence.
    """
    without_prices = re.sub(r"[$€£]\s*[0-9]+(?:\.[0-9]+)?", " ", text)
    mentions = _mentioned_reference(without_prices, reference)
    if not mentions:
        return False

    for mention in mentions:
        clause_start, clause_end = _clause_bounds(without_prices, mention.start())
        if _is_negated_reference(without_prices, mention):
            return False

        before = without_prices[clause_start:mention.start()]
        after = without_prices[mention.end():clause_end]
        before_match = _QUANTITY_BEFORE_REFERENCE.search(before)
        if before_match is not None:
            quantity_context = before[:before_match.start()]
            if _NON_QUANTITY_CONTEXT.search(quantity_context):
                before_match = None
        after_match = _QUANTITY_AFTER_REFERENCE.match(after)
        candidates = [
            int(match.group("quantity"))
            for match in (before_match, after_match)
            if match is not None
        ]

        # Zero, multiple, remote, or differently-associated quantities abstain.
        if len(candidates) != 1 or candidates[0] != quantity:
            return False

    return True


def require_source_evidence(result: ExtractionResult, *, source_text: str) -> ExtractionResult:
    """Null unsupported fields and force human review on any evidence mismatch.

    The guard is intentionally conservative. It validates association, not
    natural-language intent; unsupported syntax must be handled by review.
    """
    unquoted_source = _without_quoted_text(source_text)

    reference_counts: dict[str, int] = {}
    for item in result.items:
        if item.product_reference is not None:
            normalized = item.product_reference.upper()
            reference_counts[normalized] = reference_counts.get(normalized, 0) + 1

    corrected = []
    needs_review = False

    for item in result.items:
        reference = item.product_reference
        quantity = item.quantity

        if reference is None:
            if quantity is not None:
                quantity = None
                needs_review = True
        elif reference_counts[reference.upper()] > 1:
            # Repeated model lines must not reuse one source quantity.
            reference = None
            quantity = None
            needs_review = True
        elif not _mentioned_reference(unquoted_source, reference):
            reference = None
            quantity = None
            needs_review = True
        elif quantity is None:
            needs_review = True
        elif not _quantity_near_reference(unquoted_source, reference, quantity):
            quantity = None
            needs_review = True

        corrected.append(
            item.model_copy(
                update={
                    "product_reference": reference,
                    "quantity": quantity,
                }
            )
        )

    # If the source names a SKU that the model omitted, do not silently process
    # a partial order and do not invent the missing item.
    explicit_references = _explicit_skus(unquoted_source)
    extracted_references = {
        item.product_reference.upper()
        for item in corrected
        if item.product_reference is not None
    }
    if explicit_references - extracted_references:
        needs_review = True

    if not needs_review:
        return result
    return result.model_copy(
        update={
            "items": corrected,
            "requires_clarification": True,
        }
    )
