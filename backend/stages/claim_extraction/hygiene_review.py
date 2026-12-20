"""Post-extraction single-call LLM endpoint hygiene reviewer."""

from __future__ import annotations

import json
from typing import Any, Callable

from backend.domain.paper_domains import domain_metadata, normalize_paper_domain
from backend.providers.response_repair import validate_schema
from backend.shared.cancellation import PipelineStopped, check_cancelled

HYGIENE_REVIEW_SCHEMA: dict[str, Any] = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'drops': {
            'type': 'array',
            'items': {
                'type': 'object',
                'additionalProperties': False,
                'properties': {
                    'id': {'type': 'string', 'minLength': 1, 'maxLength': 16},
                    'reason': {'type': 'string', 'minLength': 3, 'maxLength': 240},
                },
                'required': ['id', 'reason'],
            },
        },
    },
    'required': ['drops'],
}

HYGIENE_REVIEW_SYSTEM = '''You are a strict knowledge-graph endpoint hygiene reviewer for scientific claims.
Review the extracted (subject, predicate, object, condition) list and decide which claims have an unusable, noisy, vague, or non-canonical entity name in `subject` or `object`.

KEEP BY DEFAULT:
- KEEP every claim whose `subject` and `object` are clean, self-contained scientific concepts that map well to ontology terms (crops, foods, dishes, nutrients, bioactives, agronomic/processing practices, soil properties with specific meaning like `soil fertility` / `soil structure` / `soil organic carbon`, clinical biomarkers like `low-density lipoprotein cholesterol level` / `blood glucose level`, diseases, diets).
- Clean agricultural, cooking, and food-processing practices (e.g., `boiling`, `cooking`, `soaking`, `germination`, `fermentation`, `milling`, `fortification`, `lentil fortification`, `iron fortification`, `tillage`, `conservation tillage`, `mulching`, `biochar application`, `farmyard manure application`, `crop residue retention`, `crop residue burning`) ARE valid canonical process entities in this ontology—NEVER drop a claim merely because its subject is a clean process or treatment noun.

DROP ONLY WHEN CLEARLY UNUSABLE AS A KNOWLEDGE-GRAPH ENTITY:
1. Directional/change verb clauses or awkward wording fragments (e.g., `increasing rice amount`, `decreasing phosphorus uptake`, `reduction in phytic acid concentration`, `addition of fortified lentil`, `retention of both crop residues`) — NOT clean process nouns.
2. Vague, ungroundable umbrella nouns (e.g., `soil properties`, `soil physicochemical properties`, `growth parameters`, `yield parameters`, `antinutritional factors`, `bare meal` without a named food).
3. Lab/recipe filler or experimental reagents unrelated to scientific health/agronomy outcomes (e.g., `deionized water`, `distilled water`, `buffer solution`, `hotchpotch`, `control sample`).
4. Messy slash/with-bundled entities or misplaced direction adjectives (e.g., `retention/incorporation`, `conservation tillage with residue retention`, `low iron bioavailability`, `high nutrient level`), EXCEPT standard named entities (`low-density lipoprotein`, `high-density lipoprotein`, `high-carbohydrate diet`, `high-fat diet`).

Return ONLY JSON matching `{"drops": [{"id": "C...", "reason": "..."}]}`. If all claims are clean, return `{"drops": []}`.'''.strip()


def review_extracted_endpoint_hygiene(
    candidates: list[dict[str, Any]],
    client: Any,
    paper_domain: str | None,
    emit: Callable[[str, str], None],
    *,
    batch_size: int = 60,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Review extracted claims with 1 LLM batch call per ~60 claims and drop noisy endpoints without rewriting."""
    normalized_domain = normalize_paper_domain(paper_domain)
    if not candidates or normalized_domain is None or client is None:
        return list(candidates), []

    domain_info = domain_metadata(normalized_domain) or {}
    domain_label = domain_info.get('label', normalized_domain)

    kept: list[dict[str, Any]] = []
    dropped_records: list[dict[str, Any]] = []
    has_ctx = hasattr(client, 'set_request_context')

    for start in range(0, len(candidates), max(1, batch_size)):
        check_cancelled()
        chunk = candidates[start:start + max(1, batch_size)]
        id_map = {f'C{idx}': cand for idx, cand in enumerate(chunk, 1)}
        compact_items = [
            {
                'id': cid,
                'subject': str(cand.get('subject') or ''),
                'predicate': str(cand.get('relation') or ''),
                'object': str(cand.get('object') or ''),
                'condition': str(((cand.get('fcn_claim') or {}).get('claim_condition')) or ''),
            }
            for cid, cand in id_map.items()
        ]
        user_payload = json.dumps(
            {'paper_domain': domain_label, 'claims': compact_items},
            ensure_ascii=False,
        )

        def _check(answer: Any, *, valid_ids: frozenset[str] = frozenset(id_map)) -> None:
            validate_schema(answer, HYGIENE_REVIEW_SCHEMA)
            for item in answer.get('drops', []):
                if item['id'] not in valid_ids:
                    raise ValueError(f"Unknown claim id in endpoint hygiene review: {item['id']!r}")

        drop_reasons: dict[str, str] = {}
        try:
            if has_ctx:
                client.set_request_context({'stage': 'extraction', 'task': 'endpoint_hygiene_review'})
            result = client.chat_json(
                HYGIENE_REVIEW_SYSTEM,
                user_payload,
                max_tokens=2048,
                answer_token_hint=512,
                json_schema=HYGIENE_REVIEW_SCHEMA,
                request_label='endpoint_hygiene_review',
                response_check=_check,
            )
            _check(result)
            for item in result.get('drops', []):
                drop_reasons.setdefault(item['id'], ' '.join(item['reason'].split()))
        except PipelineStopped:
            raise
        except Exception as exc:
            emit('warning', f'Endpoint hygiene review skipped due to provider error: {exc}')
            kept.extend(chunk)
            continue
        finally:
            if has_ctx:
                client.set_request_context(None)

        for cid, cand in id_map.items():
            if cid in drop_reasons:
                dropped_records.append({
                    'reason': 'llm_endpoint_hygiene_rejected',
                    'hygiene_reason': drop_reasons[cid],
                    'packet_number': cand.get('source_packet_number'),
                    'section_heading': cand.get('source_section_heading'),
                    'proposed_claim': cand,
                })
            else:
                kept.append(cand)

    return kept, dropped_records
