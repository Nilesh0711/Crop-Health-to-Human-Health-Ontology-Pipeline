"""Guide's Stage 2 Entity Card enrichment ([[Generated], [Extracted]]) prior to ontology grounding."""

from __future__ import annotations

import json
from typing import Any

from backend.domain.paper_domains import domain_metadata, normalize_paper_domain
from backend.providers.response_repair import validate_schema
from backend.providers.structured_output import SchemaValidationError

ENTITY_ENRICHMENT_VERSION = 1

_PAIR_ARRAY_SCHEMA: dict[str, Any] = {
    'type': 'array',
    'minItems': 2,
    'maxItems': 2,
    'items': {'type': 'array', 'items': {'type': 'string'}},
}

ENTITY_CARD_SCHEMA: dict[str, Any] = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'canonical_name': {'type': 'string', 'minLength': 1, 'maxLength': 160},
        'entity_kind': {
            'type': 'string',
            'enum': [
                'food',
                'nutrient_or_chemical',
                'crop_or_soil_trait',
                'agricultural_process',
                'health_outcome',
                'other',
            ],
        },
        'category': _PAIR_ARRAY_SCHEMA,
        'description': _PAIR_ARRAY_SCHEMA,
        'alt_names': _PAIR_ARRAY_SCHEMA,
        'scientific_name': _PAIR_ARRAY_SCHEMA,
        'varieties': _PAIR_ARRAY_SCHEMA,
    },
    'required': [
        'canonical_name',
        'entity_kind',
        'category',
        'description',
        'alt_names',
        'scientific_name',
        'varieties',
    ],
}

ENTITY_ENRICHMENT_SYSTEM = '''You are a structured scientific entity profiler modeled on FKG.in Stage 2 metadata extraction.
Your ONLY task is to analyze one entity mention alongside its source paper snippets and return a single valid JSON object matching the schema. Do NOT output ontology IRIs or commentary.

GOLDEN RULE OF OUTPUT:
For every metadata list field (`category`, `description`, `alt_names`, `scientific_name`, `varieties`), you MUST provide a 2-item list containing exactly two inner string lists:
  [[LIST_OF_GENERATED_VALUES], [LIST_OF_EXTRACTED_VALUES]]
1. `[LIST_OF_GENERATED_VALUES]`: High-confidence facts from general scientific/culinary knowledge (e.g., mapping regional or vernacular Indian names such as "batata" / "aloo" to "potato" and "Solanum tuberosum", or "muriate of potash" to "potassium chloride"). ALWAYS populate concise general scientific knowledge in `category[0]` and `description[0]` (do not leave all generated lists empty just because the paper snippets also describe the entity). Use `[]` if a specific optional field does not apply.
2. `[LIST_OF_EXTRACTED_VALUES]`: Values directly mentioned in the supplied paper snippets. Use `[]` if absent in the text.
- NEVER return a flat list like `["food"]`; ALWAYS return `[[...], [...]]`.
- If a value appears in `[LIST_OF_EXTRACTED_VALUES]`, do NOT repeat it in `[LIST_OF_GENERATED_VALUES]`.

FIELD RULES:
- `canonical_name`: Concise standard lowercase English/scientific noun phrase (1-4 words) that best identifies this entity cleanly for vocabulary matching (e.g., `"potato"`, `"potassium chloride"`, `"glycoalkaloid"`, `"anthocyanin"`). If the input is a named variety/cultivar (e.g., `"Badami aloo"` or `"Kufri Pukhraj"`), set `canonical_name` to its underlying food/crop species (`"potato"`) while placing the cultivar name inside `varieties`.
- `alt_names`: Synonyms, vernacular/regional names, common trade names, and abbreviations (lowercase except proper acronyms).
- `scientific_name`: ONLY populate for `food` (valid binomial taxonomic name such as `"Solanum tuberosum"`) or `nutrient_or_chemical` (official IUPAC/chemical name), retaining normal capitalization. For `crop_or_soil_trait`, `agricultural_process`, and `health_outcome`, return `[[], []]`.
- `varieties`: Specific cultivar or market-class names if applicable, else `[[], []]`.'''.strip()

_PAIR_FIELDS = ('category', 'description', 'alt_names', 'scientific_name', 'varieties')
_PRESERVE_CASE_FIELDS = frozenset({'scientific_name', 'varieties'})
_SCIENTIFIC_NAME_KINDS = frozenset({'food', 'nutrient_or_chemical'})


def has_generated_knowledge(card: dict[str, Any] | None) -> bool:
    """Return True when at least one [Generated] inner list on the Entity Card is non-empty."""
    if not isinstance(card, dict):
        return False
    return any(
        isinstance(card.get(field), list) and len(card[field]) == 2 and bool(card[field][0])
        for field in _PAIR_FIELDS
    )


def _clean_pair(raw_pair: Any, *, preserve_case: bool = False) -> list[list[str]]:
    if not isinstance(raw_pair, list) or len(raw_pair) != 2:
        raise SchemaValidationError('Entity Card fields must be [[Generated], [Extracted]] 2-element lists.')
    gen_raw, ext_raw = raw_pair
    if not isinstance(gen_raw, list) or not isinstance(ext_raw, list):
        raise SchemaValidationError('Each inner element of an Entity Card field must be a list of strings.')

    ext_out: list[str] = []
    ext_seen: set[str] = set()
    for val in ext_raw:
        text = ' '.join(str(val or '').split()).strip()
        if not text:
            continue
        key = text.casefold()
        if key not in ext_seen:
            ext_seen.add(key)
            ext_out.append(text if preserve_case else text.casefold())

    gen_out: list[str] = []
    gen_seen: set[str] = set(ext_seen)
    for val in gen_raw:
        text = ' '.join(str(val or '').split()).strip()
        if not text:
            continue
        key = text.casefold()
        if key not in gen_seen:
            gen_seen.add(key)
            gen_out.append(text if preserve_case else text.casefold())

    return [gen_out, ext_out]


def validate_and_normalize_entity_card(raw: Any) -> dict[str, Any]:
    """Validate strict [[Generated], [Extracted]] Entity Card shape and normalize values."""
    validate_schema(raw, ENTITY_CARD_SCHEMA)
    canonical = ' '.join(str(raw['canonical_name']).split()).strip().casefold()
    if not canonical:
        raise SchemaValidationError('Entity Card canonical_name must be non-empty.')
    out: dict[str, Any] = {
        'canonical_name': canonical,
        'entity_kind': raw['entity_kind'],
    }
    for field in _PAIR_FIELDS:
        out[field] = _clean_pair(raw[field], preserve_case=(field in _PRESERVE_CASE_FIELDS))
    if out['entity_kind'] not in _SCIENTIFIC_NAME_KINDS:
        out['scientific_name'] = [[], []]
    return out


def enrichment_search_queries(card: dict[str, Any] | None, original_mention: str, *, limit: int = 4) -> list[str]:
    """Extract clean, non-redundant query aliases from an Entity Card for local ontology search."""
    if not isinstance(card, dict):
        return []
    orig_low = ' '.join(str(original_mention or '').split()).strip().casefold()
    raw_candidates: list[str] = []
    if card.get('canonical_name'):
        raw_candidates.append(str(card['canonical_name']))
    for pair_key in ('scientific_name', 'alt_names'):
        pair = card.get(pair_key)
        if isinstance(pair, list) and len(pair) == 2:
            for item in (*pair[1], *pair[0]):
                text = ' '.join(str(item or '').split()).strip()
                if 2 <= len(text) <= 45:
                    raw_candidates.append(text)

    seen = {orig_low} if orig_low else set()
    queries: list[str] = []
    for cand in raw_candidates:
        cleaned = ' '.join(cand.split()).strip()
        low = cleaned.casefold()
        if not cleaned or low in seen:
            continue
        seen.add(low)
        queries.append(cleaned)
        if len(queries) >= limit:
            break
    return queries


def enrich_entity(
    client,
    mention: str,
    evidence_snippets: list[str] | tuple[str, ...],
    *,
    domain: str | None = None,
) -> dict[str, Any]:
    """Build a Guide Stage 2 [[Generated], [Extracted]] Entity Card for one unique entity."""
    norm_dom = normalize_paper_domain(domain)
    dom_meta = domain_metadata(norm_dom) if norm_dom else None
    snippets = [
        ' '.join(str(s or '').split()).strip()
        for s in (evidence_snippets or ())
        if str(s or '').strip()
    ][:3]
    user_payload = json.dumps(
        {
            'entity_mention': ' '.join(str(mention or '').split()).strip(),
            'domain': dom_meta['label'] if dom_meta else (domain or 'general scientific'),
            'paper_snippets': snippets,
        },
        ensure_ascii=False,
        indent=2,
    )
    has_ctx = hasattr(client, 'set_request_context')
    if has_ctx:
        client.set_request_context({'stage': 'entity_enrichment', 'entity': mention})
    try:
        raw = client.chat_json(
            ENTITY_ENRICHMENT_SYSTEM,
            user_payload,
            json_schema=ENTITY_CARD_SCHEMA,
            response_check=validate_and_normalize_entity_card,
            max_tokens=2048,
            answer_token_hint=300,
            request_label=f'entity enrichment: {mention}',
        )
        card = validate_and_normalize_entity_card(raw)
        if not has_generated_knowledge(card):
            retry_payload = json.dumps(
                {
                    **json.loads(user_payload),
                    'retry_note': (
                        'Previous response left all [Generated] lists empty. '
                        'Populate concise general scientific knowledge in category[0] and description[0].'
                    ),
                },
                ensure_ascii=False,
                indent=2,
            )
            retry_raw = client.chat_json(
                ENTITY_ENRICHMENT_SYSTEM,
                retry_payload,
                json_schema=ENTITY_CARD_SCHEMA,
                response_check=validate_and_normalize_entity_card,
                max_tokens=2048,
                answer_token_hint=300,
                request_label=f'entity enrichment retry: {mention}',
            )
            retried_card = validate_and_normalize_entity_card(retry_raw)
            if has_generated_knowledge(retried_card):
                card = retried_card
    finally:
        if has_ctx:
            client.set_request_context(None)
    card['enrichment_version'] = ENTITY_ENRICHMENT_VERSION
    return card
