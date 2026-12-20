"""Post-grounding canonical claim deduplication and multi-paper evidence grouping."""

from __future__ import annotations

import re
from collections import defaultdict
from typing import Any

from backend.domain.alignment import normalized_phrase
from backend.shared.storage import stable_hash

CANONICAL_CLAIM_POLICY = 'canonical-claim-dedup-v1'

_EFFECT_TYPE_EXACT: dict[str, str] = {
    'agronomy': 'agronomy',
    'agronomic': 'agronomy',
    'crop': 'agronomy',
    'yield': 'agronomy',
    'soil': 'soil',
    'processing': 'processing',
    'cooking': 'processing',
    'nutrition': 'nutrition',
    'nutritional': 'nutrition',
    'nutrient': 'nutrition',
    'metabolism': 'metabolism',
    'metabolic': 'metabolism',
    'glycemic': 'metabolism',
    'glucose': 'metabolism',
    'insulin': 'metabolism',
    'cardiovascular': 'cardiovascular',
    'cardio': 'cardiovascular',
    'heart': 'cardiovascular',
    'blood pressure': 'cardiovascular',
    'vascular': 'cardiovascular',
    'renal': 'renal',
    'kidney': 'renal',
    'digestion': 'digestion',
    'digestive': 'digestion',
    'gut': 'digestion',
    'gastrointestinal': 'digestion',
    'microbiota': 'digestion',
    'inflammation': 'inflammation',
    'anti-inflammatory': 'inflammation',
    'inflammatory': 'inflammation',
    'weight': 'weight',
    'obesity': 'weight',
    'body weight': 'weight',
    'skin': 'skin',
    'skincare': 'skin',
    'dermal': 'skin',
    'mental': 'mental',
    'health': 'health',
}

_EFFECT_TYPE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r'\b(?:nephro\w*|kidney|renal)\b', re.I), 'renal'),
    (re.compile(r'\b(?:cardio\w*|heart|blood\s+pressure|hypertensi\w*|vascular)\b', re.I), 'cardiovascular'),
    (re.compile(r'\b(?:glycemic|metaboli\w*|glucose|insulin)\b', re.I), 'metabolism'),
    (re.compile(r'\b(?:skincare|skin|dermal)\b', re.I), 'skin'),
    (re.compile(r'\b(?:agronom\w*|crop|yield)\b', re.I), 'agronomy'),
    (re.compile(r'\b(?:nutri\w*)\b', re.I), 'nutrition'),
    (re.compile(r'\b(?:gut|gastrointestinal|microbiota|digest\w*)\b', re.I), 'digestion'),
    (re.compile(r'\binflamm\w*\b', re.I), 'inflammation'),
    (re.compile(r'\b(?:obesity|body\s+weight|weight)\b', re.I), 'weight'),
)

_POS_PREDICATES = {'P1', 'P11'}
_NEG_PREDICATES = {'P2', 'P12'}
_POS_IRIS = ('RO_0019001', 'RO_0002213')
_NEG_IRIS = ('RO_0019002', 'RO_0002212')

_NEG_CUE_RE = re.compile(
    r'\b(?:decreas\w*|lower\w*|reduc\w*|mitigat\w*|attenuat\w*|inhibit\w*|invers\w*|'
    r'negative\w*|protect\w*|prevent\w*|loss\w*|leach\w*)',
    re.I,
)
_POS_CUE_RE = re.compile(
    r'\b(?:increas\w*|higher|elevat\w*|improv\w*|enhanc\w*|positive\w*|greater|promot\w*|'
    r'(?:increas\w*|higher|elevat\w*|greater|caus\w*)\s+risk)',
    re.I,
)


def normalize_effect_type(value: str | None) -> str:
    """Normalize synonymous claim_effect_type labels to one canonical category."""
    cleaned = ' '.join(str(value or '').strip().casefold().split())
    if not cleaned:
        return ''
    if cleaned in _EFFECT_TYPE_EXACT:
        return _EFFECT_TYPE_EXACT[cleaned]
    for pattern, canonical in _EFFECT_TYPE_PATTERNS:
        if pattern.search(cleaned):
            return canonical
    return cleaned


def _is_symmetric(row: dict[str, Any]) -> bool:
    orig = row.get('original_claim') or {}
    rel_b = (row.get('bindings') or {}).get('relation') or {}
    rel_iri = str(rel_b.get('iri') or orig.get('proposed_relation_iri') or '')
    return (
        orig.get('predicate_alias') == 'P5'
        or rel_iri.endswith('RO_0002610')
        or orig.get('proposed_relation_directed') is False
    )


def _canonical_key(row: dict[str, Any]) -> tuple[str, ...]:
    orig = row.get('original_claim') or {}
    bindings = row.get('bindings') or {}
    sb = bindings.get('subject') or {}
    rb = bindings.get('relation') or {}
    ob = bindings.get('object') or {}
    s_iri = str(sb.get('iri') or '').strip()
    r_iri = str(rb.get('iri') or orig.get('proposed_relation_iri') or '').strip()
    o_iri = str(ob.get('iri') or '').strip()
    if (
        s_iri and r_iri and o_iri
        and sb.get('mapping') in {'exact', 'broader'}
        and ob.get('mapping') in {'exact', 'broader'}
    ):
        if _is_symmetric(row):
            s_key, o_key = sorted((s_iri, o_iri))
        else:
            s_key, o_key = s_iri, o_iri
        return ('grounded', s_key, r_iri, o_key)
    return (
        'surface',
        normalized_phrase(orig.get('subject')),
        r_iri or normalized_phrase(orig.get('relation')),
        normalized_phrase(orig.get('object')),
    )


def _effect_direction(row: dict[str, Any]) -> str:
    orig = row.get('original_claim') or {}
    rb = (row.get('bindings') or {}).get('relation') or {}
    alias = str(orig.get('predicate_alias') or '')
    rel_iri = str(rb.get('iri') or orig.get('proposed_relation_iri') or '')
    if alias in _POS_PREDICATES or any(rel_iri.endswith(suffix) for suffix in _POS_IRIS):
        return 'positive'
    if alias in _NEG_PREDICATES or any(rel_iri.endswith(suffix) for suffix in _NEG_IRIS):
        return 'negative'

    fcn = orig.get('fcn_claim') if isinstance(orig.get('fcn_claim'), dict) else {}
    parts = [
        str(fcn.get('claim_effect') or ''),
        str(fcn.get('claim_normalized') or ''),
        str(orig.get('relation_trigger') or orig.get('relation_anchor') or ''),
    ]
    text = ' '.join(p for p in parts if p).strip()
    if not text:
        return 'neutral'
    has_neg = bool(_NEG_CUE_RE.search(text))
    has_pos = bool(_POS_CUE_RE.search(text))
    if has_neg and not has_pos:
        return 'negative'
    if has_pos and not has_neg:
        return 'positive'
    return 'neutral'


def _rep_sort_key(row: dict[str, Any]) -> tuple[Any, ...]:
    bindings = row.get('bindings') or {}
    orig = row.get('original_claim') or {}
    fcn = orig.get('fcn_claim') if isinstance(orig.get('fcn_claim'), dict) else {}
    exact_cnt = sum(
        1 for role in ('subject', 'object')
        if (bindings.get(role) or {}).get('mapping') == 'exact'
    )
    norm_text = ' '.join(str(fcn.get('claim_normalized') or '').split()).strip()
    cond_text = str(fcn.get('claim_condition') or '').strip()
    cultivar_text = str(fcn.get('cultivar_or_variety') or '').strip()
    return (
        0 if row.get('assembly_eligible') else 1,
        -exact_cnt,
        0 if norm_text else 1,
        0 if not cond_text else 1,
        0 if not cultivar_text else 1,
        len(norm_text),
        str(row.get('document_key') or ''),
        str(row.get('candidate_id') or ''),
    )


def _dedupe_strs(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in values:
        text = ' '.join(str(raw or '').split()).strip()
        if not text:
            continue
        low = text.casefold()
        if low not in seen:
            seen.add(low)
            out.append(text)
    return out


def _predicate_polarity(alias: str, rel_iri: str) -> str:
    if alias in {'P1', 'P11'} or any(rel_iri.endswith(s) for s in _POS_IRIS):
        return 'positive'
    if alias in {'P2', 'P12'} or any(rel_iri.endswith(s) for s in _NEG_IRIS):
        return 'negative'
    return 'other'


def build_canonical_claims(rows: list[dict[str, Any]], *, reference: Any = None) -> dict[str, Any]:
    """Group cross-paper grounded assertions into unique canonical claims with full evidence."""
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        groups[_canonical_key(row)].append(row)

    claims: list[dict[str, Any]] = []
    pair_index: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    for key, group_rows in groups.items():
        ordered_rows = sorted(group_rows, key=_rep_sort_key)
        rep = ordered_rows[0]
        rep_orig = rep.get('original_claim') or {}
        rep_bindings = rep.get('bindings') or {}
        sb = rep_bindings.get('subject') or {}
        rb = rep_bindings.get('relation') or {}
        ob = rep_bindings.get('object') or {}

        grounded = key[0] == 'grounded'
        s_iri = str(sb.get('iri') or '')
        o_iri = str(ob.get('iri') or '')
        r_iri = str(rb.get('iri') or rep_orig.get('proposed_relation_iri') or '')
        r_label = str(rb.get('label') or rep_orig.get('relation') or '')
        if not r_label and reference and r_iri and r_iri in getattr(reference, 'terms', {}):
            r_label = str(reference.terms[r_iri].get('label') or r_label)

        s_label = str(sb.get('label') or rep_orig.get('subject') or '')
        o_label = str(ob.get('label') or rep_orig.get('object') or '')
        symmetric = _is_symmetric(rep)
        canonical_id = 'claim-' + stable_hash('|'.join(key), 24)

        papers = sorted({str(r.get('document_key') or '') for r in group_rows if r.get('document_key')})
        domains = sorted({
            str((r.get('original_claim') or {}).get('paper_domain') or '')
            for r in group_rows
            if (r.get('original_claim') or {}).get('paper_domain')
        })

        effect_types_raw: list[str] = []
        conditions_raw: list[str] = []
        cultivars_raw: list[str] = []
        quant_raw: list[str] = []
        directions: set[str] = set()
        evidence: list[dict[str, Any]] = []

        for r in ordered_rows:
            orig = r.get('original_claim') or {}
            b = r.get('bindings') or {}
            sub_b = b.get('subject') or {}
            obj_b = b.get('object') or {}
            fcn = orig.get('fcn_claim') if isinstance(orig.get('fcn_claim'), dict) else {}
            quals = orig.get('qualifiers') if isinstance(orig.get('qualifiers'), dict) else {}

            eff_type = normalize_effect_type(fcn.get('claim_effect_type'))
            if eff_type:
                effect_types_raw.append(eff_type)
            cond = fcn.get('claim_condition') or quals.get('condition') or ''
            if cond:
                conditions_raw.append(str(cond))
            cult = fcn.get('cultivar_or_variety') or ''
            if cult:
                cultivars_raw.append(str(cult))
            qv = fcn.get('quantitative_value') or quals.get('metric') or ''
            if qv:
                quant_raw.append(str(qv))

            direction = _effect_direction(r)
            if direction in {'positive', 'negative'}:
                directions.add(direction)

            evidence.append({
                'document_key': r.get('document_key', ''),
                'candidate_id': r.get('candidate_id', ''),
                'source_page': orig.get('source_page'),
                'subject': orig.get('subject', ''),
                'object': orig.get('object', ''),
                'relation': orig.get('relation', ''),
                'claim_text': fcn.get('claim_text') or orig.get('claim_text') or '',
                'quote': orig.get('source_evidence_span') or '',
                'relation_trigger': orig.get('relation_trigger') or '',
                'fcn_claim': fcn if fcn else None,
                'paper_domain': orig.get('paper_domain') or '',
                'direction': direction,
                'assembly_eligible': bool(r.get('assembly_eligible')),
                'classification_complete': r.get('classification_complete'),
                'scope': r.get('scope', 'in_scope'),
                'subject_mapping': sub_b.get('mapping') or 'unresolved',
                'object_mapping': obj_b.get('mapping') or 'unresolved',
                'subject_reason': sub_b.get('reason') or '',
                'object_reason': obj_b.get('reason') or '',
                'source_references': orig.get('source_references') or [],
                'source_definition_context': r.get('source_definition_context') or [],
                'extraction_warnings': r.get('extraction_warnings') or [],
                'extraction_review_status': r.get('extraction_review_status'),
                'mapping_consistency_warnings': r.get('mapping_consistency_warnings') or [],
                'revision': r.get('revision'),
            })

        claim_entry: dict[str, Any] = {
            'canonical_id': canonical_id,
            'grounded': grounded,
            'assembly_eligible': any(bool(r.get('assembly_eligible')) for r in group_rows),
            'symmetric': symmetric,
            'subject_iri': s_iri,
            'subject_label': s_label,
            'subject_mapping': str(sb.get('mapping') or 'unresolved'),
            'object_iri': o_iri,
            'object_label': o_label,
            'object_mapping': str(ob.get('mapping') or 'unresolved'),
            'relation_iri': r_iri,
            'relation_label': r_label,
            'predicate_alias': str(rep_orig.get('predicate_alias') or ''),
            'representative_claim': rep_orig,
            'bindings': rep_bindings,
            'paper_count': len(papers),
            'papers': papers,
            'mention_count': len(group_rows),
            'domains': domains,
            'effect_types': sorted(set(effect_types_raw)),
            'conditions': _dedupe_strs(conditions_raw),
            'cultivars': _dedupe_strs(cultivars_raw),
            'quantitative_values': _dedupe_strs(quant_raw),
            'evidence': evidence,
            '_directions': directions,
            'evidence_stance': 'single_paper',
            'opposing_canonical_ids': [],
            'stance_note': '',
        }
        claims.append(claim_entry)
        if grounded and s_iri and o_iri:
            pair_key = tuple(sorted((s_iri, o_iri))) if symmetric else (s_iri, o_iri)
            pair_index[pair_key].append(claim_entry)

    # Second pass: detect opposing predicates or mixed directions across grounded claims
    for claim_entry in claims:
        directions = claim_entry.pop('_directions')
        opposing_ids: list[str] = []
        if claim_entry['grounded'] and claim_entry['subject_iri'] and claim_entry['object_iri']:
            pair_key = (
                tuple(sorted((claim_entry['subject_iri'], claim_entry['object_iri'])))
                if claim_entry['symmetric']
                else (claim_entry['subject_iri'], claim_entry['object_iri'])
            )
            pol = _predicate_polarity(claim_entry['predicate_alias'], claim_entry['relation_iri'])
            if pol in {'positive', 'negative'}:
                opp_pol = 'negative' if pol == 'positive' else 'positive'
                for peer in pair_index.get(pair_key, ()):
                    if peer['canonical_id'] == claim_entry['canonical_id']:
                        continue
                    peer_pol = _predicate_polarity(peer['predicate_alias'], peer['relation_iri'])
                    if peer_pol == opp_pol:
                        opposing_ids.append(peer['canonical_id'])

        if directions == {'positive', 'negative'}:
            claim_entry['evidence_stance'] = 'mixed'
            claim_entry['stance_note'] = 'Mixed directions reported across studies or conditions'
        elif opposing_ids:
            claim_entry['evidence_stance'] = 'opposing_exists'
            claim_entry['opposing_canonical_ids'] = sorted(set(opposing_ids))
            claim_entry['stance_note'] = 'Opposing direction reported under other conditions or studies'
        elif claim_entry['paper_count'] > 1:
            claim_entry['evidence_stance'] = 'corroborated'
            claim_entry['stance_note'] = f"Supported by {claim_entry['paper_count']} papers"
        else:
            claim_entry['evidence_stance'] = 'single_paper'
            claim_entry['stance_note'] = ''

    claims.sort(
        key=lambda c: (
            -c['paper_count'],
            -c['mention_count'],
            c['subject_label'].casefold(),
            c['relation_label'].casefold(),
            c['object_label'].casefold(),
        )
    )

    total_assertions = len(rows)
    canonical_count = len(claims)
    unique_entity_keys: set[str] = set()
    total_entities = 0
    for row in rows:
        bindings = row.get('bindings') or {}
        orig = row.get('original_claim') or {}
        for role in ('subject', 'object'):
            total_entities += 1
            binding = bindings.get(role) or {}
            iri = str(binding.get('canonical_iri') or binding.get('iri') or '').strip()
            if iri and binding.get('mapping') in {'exact', 'broader'}:
                unique_entity_keys.add(f'iri:{iri}')
            else:
                surface = str(orig.get(role) or binding.get('label') or '').strip().casefold()
                unique_entity_keys.add(f'surface:{surface}')
    summary = {
        'total_assertions': total_assertions,
        'canonical_claims': canonical_count,
        'unique_entities': len(unique_entity_keys),
        'total_entities': total_entities,
        'deduplicated_mentions': max(0, total_assertions - canonical_count),
        'multi_paper_claims': sum(1 for c in claims if c['paper_count'] > 1),
        'mixed_or_opposing_claims': sum(1 for c in claims if c['evidence_stance'] in {'mixed', 'opposing_exists'}),
        'grounded_canonical_claims': sum(1 for c in claims if c['grounded']),
    }
    return {
        'policy': CANONICAL_CLAIM_POLICY,
        'summary': summary,
        'claims': claims,
    }
