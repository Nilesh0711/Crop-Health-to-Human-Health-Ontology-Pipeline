"""Tests for post-grounding canonical claim deduplication and multi-paper grouping."""

from __future__ import annotations

import json
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.config.pipeline import ONTOLOGY_WORKSPACE_DIRECTORY as DIRECTORY
from backend.ontology.catalog import catalog as load_catalog
from backend.shared.ontology_browser import create_router
from backend.stages.ontology_grounding.claim_deduplication import (
    CANONICAL_CLAIM_POLICY,
    build_canonical_claims,
    normalize_effect_type,
)

FOODON_POTATO = 'http://purl.obolibrary.org/obo/FOODON_03315354'
CDNO_POTASSIUM = 'http://purl.obolibrary.org/obo/CDNO_0000033'
MONDO_T2D = 'http://purl.obolibrary.org/obo/MONDO_0005148'
FOODON_BOILING = 'http://purl.obolibrary.org/obo/FOODON_03450014'
TO_VITAMIN_C = 'http://purl.obolibrary.org/obo/TO_0000465'
RO_HAS_PART = 'http://purl.obolibrary.org/obo/RO_0002351'
RO_CORRELATED = 'http://purl.obolibrary.org/obo/RO_0002610'
RO_POS_REG_CHAR = 'http://purl.obolibrary.org/obo/RO_0019001'
RO_NEG_REG_CHAR = 'http://purl.obolibrary.org/obo/RO_0019002'


def _row(
    doc: str,
    cid: str,
    subj: str,
    s_iri: str,
    pred_alias: str,
    rel_label: str,
    r_iri: str,
    obj: str,
    o_iri: str,
    *,
    s_map: str = 'exact',
    o_map: str = 'exact',
    effect: str = '',
    effect_type: str = '',
    condition: str = '',
    cultivar: str = '',
    quant: str = '',
    page: int = 1,
    eligible: bool = True,
):
    return {
        'document_key': doc,
        'candidate_id': cid,
        'scope': 'in_scope',
        'assembly_eligible': eligible,
        'original_claim': {
            'subject': subj,
            'relation': rel_label,
            'object': obj,
            'predicate_alias': pred_alias,
            'proposed_relation_iri': r_iri,
            'paper_domain': 'potato_human_health',
            'source_page': page,
            'source_evidence_span': f'{subj} {rel_label} {obj} ({doc}).',
            'fcn_claim': {
                'claim_normalized': f'{subj} {rel_label} {obj}',
                'claim_effect': effect,
                'claim_effect_type': effect_type,
                'claim_condition': condition,
                'cultivar_or_variety': cultivar,
                'quantitative_value': quant,
            },
        },
        'bindings': {
            'subject': {'iri': s_iri, 'label': subj, 'mapping': s_map, 'denotation': 'concept', 'reason': 'Exact.'},
            'relation': {'iri': r_iri, 'label': rel_label, 'mapping': 'exact', 'fixed_from_extraction': True},
            'object': {'iri': o_iri, 'label': obj, 'mapping': o_map, 'denotation': 'concept', 'reason': 'Exact.'},
        },
    }


def test_normalize_effect_type_variants():
    assert normalize_effect_type('skincare') == 'skin'
    assert normalize_effect_type('Kidney') == 'renal'
    assert normalize_effect_type('blood pressure') == 'cardiovascular'
    assert normalize_effect_type('Glycemic') == 'metabolism'
    assert normalize_effect_type('Crop yield') == 'agronomy'
    assert normalize_effect_type('nutritional') == 'nutrition'


def test_cross_paper_grouping_and_evidence_preservation():
    rows = [
        _row(
            'Paper_A', 'c1', 'potato', FOODON_POTATO, 'P7', 'has part', RO_HAS_PART,
            'dietary potassium', CDNO_POTASSIUM,
            effect_type='Nutritional', condition='raw', cultivar='Kufri Jyoti', quant='420 mg/100g', page=2,
        ),
        _row(
            'Paper_B', 'c2', 'potatoes', FOODON_POTATO, 'P7', 'has part', RO_HAS_PART,
            'potassium', CDNO_POTASSIUM,
            effect_type='nutrition', condition='boiled', quant='320 mg/100g', page=5,
        ),
    ]
    res = build_canonical_claims(rows)
    assert res['policy'] == CANONICAL_CLAIM_POLICY
    assert res['summary']['total_assertions'] == 2
    assert res['summary']['canonical_claims'] == 1
    assert res['summary']['deduplicated_mentions'] == 1
    assert res['summary']['multi_paper_claims'] == 1

    claim = res['claims'][0]
    assert claim['paper_count'] == 2
    assert claim['mention_count'] == 2
    assert claim['papers'] == ['Paper_A', 'Paper_B']
    assert claim['evidence_stance'] == 'corroborated'
    assert claim['effect_types'] == ['nutrition']
    assert claim['conditions'] == ['boiled', 'raw']
    assert claim['cultivars'] == ['Kufri Jyoti']
    assert claim['quantitative_values'] == ['320 mg/100g', '420 mg/100g']
    assert len(claim['evidence']) == 2


def test_representative_claim_prefers_general_concise_mention():
    narrow = _row(
        'Paper_A', 'c1', 'potato', FOODON_POTATO, 'P7', 'has part', RO_HAS_PART,
        'carbohydrate', CDNO_POTASSIUM,
        condition='gluten-free', cultivar='Kufri Jyoti', quant='20 g/100g',
    )
    narrow['original_claim']['fcn_claim']['claim_normalized'] = (
        'potato is a key source of nutrient-dense carbohydrate'
    )
    general = _row(
        'Paper_B', 'c2', 'potato', FOODON_POTATO, 'P7', 'has part', RO_HAS_PART,
        'carbohydrate', CDNO_POTASSIUM,
        condition='', cultivar='',
    )
    general['original_claim']['fcn_claim']['claim_normalized'] = 'potato contains carbohydrate'

    res = build_canonical_claims([narrow, general])
    assert res['summary']['canonical_claims'] == 1
    claim = res['claims'][0]
    assert claim['representative_claim']['fcn_claim']['claim_normalized'] == 'potato contains carbohydrate'
    assert len(claim['evidence']) == 2


def test_symmetric_p5_and_mixed_or_opposing_detection():
    rows = [
        # Symmetric P5 reversed endpoints, opposite effect directions
        _row(
            'Paper_Boiled', 'c1', 'potato', FOODON_POTATO, 'P5', 'correlated with', RO_CORRELATED,
            'type 2 diabetes', MONDO_T2D,
            effect='lower risk of type 2 diabetes', condition='boiled intake',
        ),
        _row(
            'Paper_Fried', 'c2', 'type 2 diabetes', MONDO_T2D, 'P5', 'correlated with', RO_CORRELATED,
            'potato', FOODON_POTATO,
            effect='increases risk of type 2 diabetes', condition='fried intake',
        ),
        # Opposing P1 vs P2 on same grounded pair
        _row(
            'Paper_C', 'c3', 'boiling', FOODON_BOILING, 'P1', 'positively regulates characteristic', RO_POS_REG_CHAR,
            'vitamin C', TO_VITAMIN_C,
        ),
        _row(
            'Paper_D', 'c4', 'boiling', FOODON_BOILING, 'P2', 'negatively regulates characteristic', RO_NEG_REG_CHAR,
            'vitamin C', TO_VITAMIN_C,
        ),
    ]
    res = build_canonical_claims(rows)
    assert res['summary']['canonical_claims'] == 3
    assert res['summary']['mixed_or_opposing_claims'] == 3

    p5_claims = [c for c in res['claims'] if c['predicate_alias'] == 'P5']
    assert len(p5_claims) == 1
    assert p5_claims[0]['symmetric'] is True
    assert p5_claims[0]['paper_count'] == 2
    assert p5_claims[0]['evidence_stance'] == 'mixed'

    opp_claims = [c for c in res['claims'] if c['predicate_alias'] in {'P1', 'P2'}]
    assert len(opp_claims) == 2
    assert all(c['evidence_stance'] == 'opposing_exists' for c in opp_claims)


def test_assertions_endpoint_grouped_vs_individual(tmp_path):
    ont_dir = tmp_path / 'ontology'
    ws = ont_dir / DIRECTORY
    ws.mkdir(parents=True)
    ref = load_catalog()

    rows = [
        _row('Paper_A', 'c1', 'potato', FOODON_POTATO, 'P7', 'has part', RO_HAS_PART, 'potassium', CDNO_POTASSIUM),
        _row('Paper_B', 'c2', 'potato', FOODON_POTATO, 'P7', 'has part', RO_HAS_PART, 'potassium', CDNO_POTASSIUM),
    ]
    snapshot = {
        'version': 2,
        'catalog_signature': ref.signature,
        'rules_signature': ref.rules_signature,
        'assertions': rows,
        'entities': [],
        'counts': {},
        'stale': False,
    }
    (ws / 'snapshot.json').write_text(json.dumps(snapshot), encoding='utf-8')

    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(ONTOLOGY_DIR=ont_dir), read_only=True))
    client = TestClient(app)

    grouped_res = client.get('/api/ontology/assertions?scope=in_scope&grouped=true')
    assert grouped_res.status_code == 200
    gbody = grouped_res.json()
    assert gbody['grouped'] is True
    assert gbody['total'] == 1
    assert gbody['raw_total'] == 2
    assert gbody['assertions'] == []
    assert len(gbody['canonical_claims']) == 1
    assert gbody['canonical_claims'][0]['paper_count'] == 2

    indiv_res = client.get('/api/ontology/assertions?scope=in_scope&grouped=false')
    assert indiv_res.status_code == 200
    ibody = indiv_res.json()
    assert ibody['total'] == 2
    assert len(ibody['assertions']) == 2
