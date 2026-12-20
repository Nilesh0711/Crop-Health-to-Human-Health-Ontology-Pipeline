"""Unit tests for Indian potato domain routing, FCN prompts, and closed ontology scopes."""

from __future__ import annotations

import json
from pathlib import Path
from pypdf import PdfWriter
import pytest
from pydantic import ValidationError

from backend.api.contracts import RunOptions
from backend.domain.extraction_review import extraction_warnings
from backend.domain.paper_domains import (
    PAPER_DOMAIN_IDS,
    allowed_ontology_sources,
    detect_paper_domain,
    normalize_paper_domain,
)
from backend.ontology.catalog import catalog as load_catalog
from backend.ontology.inventory import open_inventory
from backend.pipelines.pathways import saved_grounding_claims
from backend.providers.response_repair import validate_schema
from backend.shared.artifacts import save_rows
from backend.shared.storage import file_hash
from backend.stages.claim_extraction.contract import (
    CLOSED_EXTRACTION_CONTRACT_VERSION,
    CLOSED_EXTRACTION_RESPONSE_SCHEMA,
    CLOSED_PREDICATE_SET_VERSION,
    DOMAIN_CLOSED_EXTRACTION_RESPONSE_SCHEMA,
    closed_predicate_whitelist_digest,
    normalize_fcn_claim,
)
from backend.stages.claim_extraction.extractor import _closed_endpoint_hygiene_issue, extract_claims
from backend.stages.claim_extraction.prompt import CLOSED_RELATION_ADDENDUM, build_extraction_prompt
from backend.stages.claim_extraction.targeting import build_extraction_targets


def test_detect_paper_domain_override_manifest_and_keywords():
    domain, reason = detect_paper_domain(
        Path('Any_Random_Name.pdf'),
        requested_domain='potato_human_health',
    )
    assert domain == 'potato_human_health'
    assert reason == 'user_selected'

    manifest_domain, manifest_reason = detect_paper_domain(
        Path('Bansal_2025_Indian_Potato_PSB_Biofertilizer_Soil_Nutrients.pdf'),
    )
    assert manifest_domain == 'indian_soil_agronomy'
    assert manifest_reason == 'corpus_manifest'

    kw_comp, kw_reason = detect_paper_domain(
        Path('Unlisted_Cooking_Study.pdf'),
        title='Boiling and leaching effects on mineral retention and phytate in potato',
        manifest_path=Path('nonexistent_manifest.json'),
    )
    assert kw_comp == 'potato_composition_processing'
    assert kw_reason.startswith('keyword_score:')

    kw_health, _ = detect_paper_domain(
        Path('Unlisted_Clinic.pdf'),
        title='Dietary intake of resistant starch from potato improves glycemic response in clinical trial',
        manifest_path=Path('nonexistent_manifest.json'),
    )
    assert kw_health == 'potato_human_health'

    assert normalize_paper_domain('auto') is None
    with pytest.raises(ValueError):
        normalize_paper_domain('invalid_domain')


def test_domain_prompts_and_fcn_schema_compatibility():
    reference = load_catalog()
    prompts = {
        dom: build_extraction_prompt(0, 'target_context', closed_relations=True, reference=reference, paper_domain=dom)
        for dom in PAPER_DOMAIN_IDS
    }
    assert 'INDIAN SOIL & CROP AGRONOMY' in prompts['indian_soil_agronomy']
    assert 'INDIAN FOOD COMPOSITION & PROCESSING' in prompts['potato_composition_processing']
    assert 'INDIAN DIET & HUMAN HEALTH' in prompts['potato_human_health']
    for prompt in prompts.values():
        assert 'STREAMLINED FCN STRUCTURED CLAIM GRAMMAR' in prompt

    legacy_item = {
        'subject': 'potato',
        'predicate_alias': 'P7',
        'object': 'dietary phosphorus',
        'relation_anchor': 'contributed',
        'qualifiers': {'metric': '5% or more'},
        'evidence_sentence_ids': [1],
    }
    validate_schema({'claims': [legacy_item]}, CLOSED_EXTRACTION_RESPONSE_SCHEMA)

    fcn_item = {
        **legacy_item,
        'fcn_claim': {
            'claim_normalized': 'contributes to daily phosphorus intake',
            'claim_property': 'contributes 5% or more of daily phosphorus intake',
            'claim_effect': '',
            'claim_effect_type': 'nutrition',
            'claim_mechanism': '',
            'claim_condition': 'NHANES 2003-2006',
            'cultivar_or_variety': '',
            'quantitative_value': '5% or more of daily intake',
            'geographic_context': 'United States',
            'temporal_context': '2003-2006',
            'community_context': 'children and adolescents',
        },
    }
    validate_schema({'claims': [fcn_item]}, CLOSED_EXTRACTION_RESPONSE_SCHEMA)
    norm = normalize_fcn_claim(fcn_item['fcn_claim'], fcn_item)
    assert set(norm) == {
        'claim_normalized', 'claim_property', 'claim_effect', 'claim_effect_type',
        'claim_mechanism', 'claim_condition', 'cultivar_or_variety', 'quantitative_value',
        'geographic_context', 'temporal_context', 'community_context',
    }
    assert norm['claim_normalized'] == 'potato contributes to daily phosphorus intake'
    assert norm['quantitative_value'] == '5% or more of daily intake'


def test_food_health_rejects_tautological_intake_p8():
    issue = _closed_endpoint_hygiene_issue(
        {'subject': 'daily intake', 'predicate_alias': 'P8', 'object': 'phosphorus'},
        paper_domain='potato_human_health',
    )
    assert issue is not None
    assert _closed_endpoint_hygiene_issue(
        {'subject': 'potato', 'predicate_alias': 'P7', 'object': 'dietary phosphorus'},
        paper_domain='potato_human_health',
    ) is None


def test_run_options_paper_domain_validation():
    for dom in ('auto', *PAPER_DOMAIN_IDS):
        opts = RunOptions(paper_domain=dom)
        assert opts.paper_domain == dom
    with pytest.raises(ValidationError):
        RunOptions(paper_domain='open_world')


def test_inventory_candidates_strict_domain_ontology_filter():
    core_class_sources = {
        'agro.owl', 'foodon.owl', 'cdno.owl', 'ons.owl', 'envo.owl', 'peco.owl',
        'to.owl', 'po.owl', 'chebi.owl.gz', 'cmo.owl', 'mondo.owl',
        'transformon.owl', 'agrovoc.nt', 'indian_food_agro_ext.ttl',
        'co_320.owl', 'co_321.owl', 'co_324.owl', 'co_327.owl',
        'co_330.owl', 'co_334.owl', 'co_338.owl', 'co_341.owl', 'co_357.owl',
    }
    dropped_sources = {
        'ncbitaxon.owl.gz', 'ecto.owl', 'pato.owl',
        'oba.owl', 'hp.owl', 'go.owl', 'uo.owl',
    }
    for dom in PAPER_DOMAIN_IDS:
        allowed = allowed_ontology_sources(dom)
        assert core_class_sources <= allowed
        assert not (allowed & dropped_sources)

    reference = load_catalog()
    inv = open_inventory()

    soil_sources = allowed_ontology_sources('indian_soil_agronomy')
    agro_hits = inv.candidates(
        reference,
        'farmyard manure',
        'material',
        'Farmyard manure improved Indian soil organic carbon and rice yield.',
        (),
        allowed_sources=soil_sources,
    )
    assert any(h.get('iri', '').endswith('AGRO_00000076') for h in agro_hits)

    health_sources = allowed_ontology_sources('potato_human_health')
    ons_hits = inv.candidates(
        reference,
        'calculated total fat intake',
        'trait or measurement',
        'Dietary intake was measured in Indian adults.',
        (),
        allowed_sources=health_sources,
    )
    assert any(h.get('iri', '').endswith('ONS_0000025') for h in ons_hits)
    soil_hits = inv.candidates(
        reference,
        'phosphorus uptake',
        'trait or measurement',
        'Liquid PSB biofertilizer increased potato tuber yield and phosphorus uptake in Indian soil.',
        (),
        allowed_sources=soil_sources,
    )
    assert soil_hits
    assert {h['source'] for h in soil_hits} <= soil_sources

    # Bridge check 1: potato tuber resolves in FoodOn inside indian_soil_agronomy
    soil_potato_hits = inv.candidates(
        reference,
        'potato tuber',
        'food',
        'Potato tubers contain starch and proteins.',
        (),
        allowed_sources=soil_sources,
        enrichment_queries=['potato'],
    )
    assert any(h['iri'] == 'http://purl.obolibrary.org/obo/FOODON_03315354' for h in soil_potato_hits)

    comp_sources = allowed_ontology_sources('potato_composition_processing')
    assert 'to.owl' in comp_sources
    comp_hits = inv.candidates(
        reference,
        'potato phosphorus content',
        'characteristic',
        'Double-boiling leaching reduced potato phosphorus content.',
        (),
        allowed_sources=comp_sources,
    )
    assert comp_hits
    assert {h['source'] for h in comp_hits} <= comp_sources
    assert any(h['source'] == 'to.owl' and h['label'].casefold() == 'phosphorus content' for h in comp_hits)

    # Bridge check 2: hyperglycaemia resolves in MONDO inside potato_composition_processing
    comp_disease_hits = inv.candidates(
        reference,
        'hyperglycaemia',
        'disease or condition',
        'Potato resistant starch helps prevent hyperglycaemia.',
        (),
        allowed_sources=comp_sources,
    )
    assert any(h['source'] == 'mondo.owl' for h in comp_disease_hits)

    health_sources = allowed_ontology_sources('potato_human_health')
    health_hits = inv.candidates(
        reference,
        'chronic kidney disease',
        'health outcome',
        'Leached potato reduced serum phosphate exposure in patients with chronic kidney disease.',
        (),
        allowed_sources=health_sources,
    )
    assert health_hits
    assert {h['source'] for h in health_hits} <= health_sources


def _make_blank_pdf(path: Path) -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    writer.write(path)


def test_standalone_domain_prompts_omit_legacy_phosphorus_only_exclusion():
    reference = load_catalog()
    legacy_prompt = build_extraction_prompt(0, 'target_context', closed_relations=True, reference=reference, paper_domain=None)
    assert CLOSED_RELATION_ADDENDUM.strip() in legacy_prompt
    assert 'without phosphorus' in legacy_prompt

    item_schema = DOMAIN_CLOSED_EXTRACTION_RESPONSE_SCHEMA['properties']['claims']['items']
    assert 'qualifiers' not in item_schema['properties']
    assert 'qualifiers' not in item_schema['required']
    assert 'fcn_claim' in item_schema['required']

    for dom in PAPER_DOMAIN_IDS:
        dom_prompt = build_extraction_prompt(0, 'target_context', closed_relations=True, reference=reference, paper_domain=dom)
        assert 'P1-P12' in dom_prompt
        assert 'RO:0019001' in dom_prompt
        assert 'STREAMLINED FCN STRUCTURED CLAIM GRAMMAR' in dom_prompt
        assert 'without phosphorus' not in dom_prompt
        assert 'ACTIVE APPLICATION SCOPE' not in dom_prompt
        assert 'qualifiers.' not in dom_prompt


def _run_mocked_extract(tmp_path: Path, reference, sentence: str, claim_item: dict, paper_domain: str):
    pdf = tmp_path / 'sample.pdf'
    _make_blank_pdf(pdf)
    packet = build_extraction_targets([{
        'packet_number': 1,
        'section_heading': 'Results',
        'page_start': 1,
        'page_end': 1,
        'word_count': len(sentence.split()),
        'estimated_token_count': 60,
        'sentences': [{'text': sentence, 'page': 1}],
    }], 200)[0]

    class Client:
        def chat_json(self, system, user, **kwargs):
            answer = {'claims': [claim_item]}
            kwargs['response_check'](answer)
            return answer

    return pdf, extract_claims(
        pdf, Client(), 0, lambda *a: None,
        packets=[packet],
        prepared_targets=True,
        extraction_mode='target_context',
        target_words=200,
        bibliography={},
        closed_relations=True,
        reference=reference,
        paper_domain=paper_domain,
    )


def test_domain_claims_preserve_exact_mapping_and_pass_saved_grounding_claims(tmp_path):
    reference = load_catalog()

    # 1. Bansal_2025: "significant improvement ... over the respective control treatment" + liquid formulation subject
    bansal_sentence = (
        'Two-year field evaluations of the liquid formulation in potato variety Kufri Pukhraj '
        'with different phosphorus dosages revealed a significant improvement in potato tuber yield '
        'over the respective control treatment.'
    )
    bansal_item = {
        'subject': 'liquid formulation',
        'predicate_alias': 'P1',
        'object': 'potato tuber yield',
        'subject_anchor': 'liquid formulation',
        'relation_anchor': 'significant improvement',
        'object_anchor': 'potato tuber yield',
        'evidence_sentence_ids': [1],
        'fcn_claim': {
            'claim_normalized': 'liquid formulation increases potato tuber yield',
            'claim_property': '',
            'claim_effect': 'significant improvement in potato tuber yield',
            'claim_effect_type': 'agronomy',
            'claim_condition': 'over respective control treatment',
            'cultivar_or_variety': 'Kufri Pukhraj',
            'temporal_context': 'two-year field trial',
        },
    }
    (tmp_path / 'bansal1').mkdir()
    pdf1, (cands1, rejected1, _diags1) = _run_mocked_extract(
        tmp_path / 'bansal1', reference, bansal_sentence, bansal_item, 'indian_soil_agronomy',
    )
    assert rejected1 == {}
    assert len(cands1) == 1
    assert cands1[0]['qualifiers'] == {}
    assert cands1[0]['proposed_relation_mapping'] == 'exact'
    assert cands1[0]['extraction_warnings'] == []
    assert cands1[0]['extraction_review_status'] == 'not_flagged'
    assert extraction_warnings(cands1[0]) == []

    from backend.stages.ontology_grounding.grounder import request_packet
    grounding_pkt, _ = request_packet(cands1, reference, inventory=open_inventory(), default_paper_domain='indian_soil_agronomy')
    assert grounding_pkt['claims']['C1']['fcn_claim']['cultivar_or_variety'] == 'Kufri Pukhraj'
    assert 'qualifiers' not in grounding_pkt['claims']['C1']

    # Verify saved_grounding_claims() accepts the candidate cleanly
    out_dir = tmp_path / 'out1'
    out_dir.mkdir()
    save_rows(out_dir / 'candidates.jsonl', cands1)
    save_rows(out_dir / 'extraction_packets.jsonl', [{'status': 'completed', 'target_id': 't1'}])
    (out_dir / 'pipeline_checkpoint.json').write_text(json.dumps({
        'extraction_complete': True,
        'extraction_contract_version': CLOSED_EXTRACTION_CONTRACT_VERSION,
        'predicate_set_version': CLOSED_PREDICATE_SET_VERSION,
        'predicate_whitelist_sha256': closed_predicate_whitelist_digest(),
        'pdf_sha256': file_hash(pdf1),
    }), encoding='utf-8')
    saved = saved_grounding_claims(out_dir)
    assert len(saved) == 1

    # 2. Bansal_2025: "Adequate P nutrition also accelerates early maturity."
    (tmp_path / 'bansal2').mkdir()
    accel_sentence = 'Adequate P nutrition also accelerates early maturity.'
    accel_item = {
        'subject': 'adequate phosphorus nutrition',
        'predicate_alias': 'P1',
        'object': 'early maturity',
        'subject_anchor': 'Adequate P nutrition',
        'relation_anchor': 'accelerates',
        'object_anchor': 'early maturity',
        'evidence_sentence_ids': [1],
        'fcn_claim': {
            'claim_normalized': 'adequate phosphorus nutrition accelerates early maturity',
            'claim_property': '',
            'claim_effect': 'accelerates early maturity',
            'claim_condition': 'adequate phosphorus nutrition',
        },
    }
    _, (cands2, rejected2, _) = _run_mocked_extract(
        tmp_path / 'bansal2', reference, accel_sentence, accel_item, 'indian_soil_agronomy',
    )
    assert rejected2 == {}
    assert len(cands2) == 1
    assert cands2[0]['extraction_warnings'] == []

    # 3. FoodResearch_2026: causal leaching reduction alongside comparison wording
    (tmp_path / 'food1').mkdir()
    leach_sentence = (
        'Following double-boiling leaching, phosphorus reductions were lower in absolute terms '
        'but still meaningful, ranging from 38.6% in potato.'
    )
    leach_item = {
        'subject': 'double-boiling leaching',
        'predicate_alias': 'P2',
        'object': 'potato phosphorus content',
        'subject_anchor': 'double-boiling leaching',
        'relation_anchor': 'phosphorus reductions were lower in absolute terms',
        'object_anchor': 'potato',
        'evidence_sentence_ids': [1],
        'fcn_claim': {
            'claim_normalized': 'double-boiling leaching reduces potato phosphorus content',
            'claim_property': '',
            'claim_effect': 'reduces potato phosphorus content by 38.6%',
            'quantitative_value': '38.6% reduction',
            'claim_condition': 'before leaching',
        },
    }
    _, (cands3, rejected3, _) = _run_mocked_extract(
        tmp_path / 'food1', reference, leach_sentence, leach_item, 'potato_composition_processing',
    )
    assert rejected3 == {}
    assert len(cands3) == 1
    assert cands3[0]['proposed_relation_mapping'] == 'exact'
    assert cands3[0]['extraction_warnings'] == []

    # 4. Bare static comparative sentence without causal change action is STILL rejected
    (tmp_path / 'food2').mkdir()
    comp_sentence = 'Group A had 12% lower phosphorus content than Group B.'
    comp_item = {
        'subject': 'Group A',
        'predicate_alias': 'P2',
        'object': 'phosphorus content',
        'subject_anchor': 'Group A',
        'relation_anchor': 'had 12% lower',
        'object_anchor': 'phosphorus content',
        'evidence_sentence_ids': [1],
        'fcn_claim': {
            'claim_normalized': 'group a had lower phosphorus content',
            'claim_property': '12% lower phosphorus content',
            'claim_effect': '',
            'claim_condition': 'compared to Group B',
        },
    }
    _, (cands4, rejected4, diags4) = _run_mocked_extract(
        tmp_path / 'food2', reference, comp_sentence, comp_item, 'potato_composition_processing',
    )
    assert not cands4
    assert rejected4 == {'unsupported_closed_relation': 1}
    assert any(
        w['code'] == 'possible_unsupported_closed_relation'
        for w in diags4[0]['proposed_claim']['extraction_warnings']
    )


def test_extracted_claims_endpoint_returns_ungrounded_claims_and_filters(tmp_path):
    from types import SimpleNamespace
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.shared.ontology_browser import create_router

    ont_dir = tmp_path / 'ontology'
    doc_a = ont_dir / 'Doc_A'
    doc_b = ont_dir / 'Doc_B'
    doc_grounded = ont_dir / 'Doc_Grounded'
    for d in (doc_a, doc_b, doc_grounded):
        d.mkdir(parents=True)

    save_rows(doc_a / 'candidates.jsonl', [{
        'candidate_id': 'c1',
        'subject': 'potato',
        'relation': 'has part',
        'object': 'dietary phosphorus',
        'paper_domain': 'potato_human_health',
        'fcn_claim': {'claim_normalized': 'potato contains dietary phosphorus'},
    }])
    (doc_a / 'summary.json').write_text(json.dumps({
        'paper_domain': 'potato_human_health',
        'paper_domain_label': 'Potato Nutrition & Human Health',
    }), encoding='utf-8')

    save_rows(doc_b / 'candidates.jsonl', [{
        'candidate_id': 'c2',
        'subject': 'double-boiling leaching',
        'relation': 'negatively regulates characteristic',
        'object': 'potato phosphorus content',
        'fcn_claim': {'claim_normalized': 'double-boiling leaching reduces potato phosphorus content'},
    }])
    (doc_b / 'summary.json').write_text(json.dumps({
        'paper_domain': 'potato_composition_processing',
        'paper_domain_label': 'Potato Composition & Processing',
    }), encoding='utf-8')

    save_rows(doc_grounded / 'candidates.jsonl', [{'candidate_id': 'c3', 'subject': 'a', 'relation': 'r', 'object': 'b'}])
    save_rows(doc_grounded / 'ontology_grounding.jsonl', [{'candidate_id': 'c3'}])

    app = FastAPI()
    app.include_router(create_router(SimpleNamespace(ONTOLOGY_DIR=ont_dir), read_only=True))
    client = TestClient(app)

    res = client.get('/api/ontology/extracted-claims')
    assert res.status_code == 200
    body = res.json()
    assert body['total'] == 2
    assert body['documents'] == ['Doc_A', 'Doc_B']
    assert [item['candidate_id'] for item in body['claims']] == ['c1', 'c2']
    assert body['claims'][0]['paper_domain_label'] == 'Potato Nutrition & Human Health'
    assert body['claims'][1]['paper_domain'] == 'potato_composition_processing'

    res_doc = client.get('/api/ontology/extracted-claims?document=Doc_A')
    assert res_doc.status_code == 200
    assert [item['candidate_id'] for item in res_doc.json()['claims']] == ['c1']

    res_q = client.get('/api/ontology/extracted-claims?q=leaching')
    assert res_q.status_code == 200
    assert [item['candidate_id'] for item in res_q.json()['claims']] == ['c2']

    res_assert = client.get('/api/ontology/assertions')
    assert res_assert.status_code == 200
    assert res_assert.json()['stale'] is False


def test_quantifier_condition_stripping_and_domain_hygiene_guards():
    from backend.stages.claim_extraction.extractor import _proposed_candidate

    reference = load_catalog()
    comp_prompt = build_extraction_prompt(
        0, 'target_context', closed_relations=True, reference=reference, paper_domain='potato_composition_processing',
    )
    assert 'STRICT FOOD-ANCHOR RULE' in comp_prompt
    assert 'conventional binding agents' in comp_prompt
    assert 'F2 snack' in comp_prompt

    cand = _proposed_candidate({
        'subject': 'leached potato snack',
        'predicate_alias': 'P7',
        'object': 'dietary phosphorus',
        'qualifiers': {'condition': 'many', 'metric': '28 mg/100 g'},
        'fcn_claim': {
            'claim_normalized': 'leached potato snack contains dietary phosphorus',
            'claim_property': 'contains 28 mg/100 g dietary phosphorus',
            'claim_effect': '',
            'quantitative_value': '28 mg/100 g',
            'claim_condition': 'many',
        },
    })
    assert 'condition' not in cand['qualifiers']
    assert cand['fcn_claim']['claim_condition'] == ''

    for bad_subject, domain in (
        ('F2 snack', 'potato_composition_processing'),
        ('conventional binding agents', 'potato_composition_processing'),
        ('finished snack', 'potato_composition_processing'),
        ('casein powder', 'potato_composition_processing'),
        ('T8 treatment', 'indian_soil_agronomy'),
    ):
        assert _closed_endpoint_hygiene_issue(
            {'subject': bad_subject, 'predicate_alias': 'P7', 'object': 'phosphorus'},
            paper_domain=domain,
        ) is not None

    assert _closed_endpoint_hygiene_issue(
        {'subject': 'phosphate solubilization', 'predicate_alias': 'P8', 'object': 'Fe3(PO4)2'},
        paper_domain='indian_soil_agronomy',
    ) is not None

    assert _closed_endpoint_hygiene_issue(
        {'subject': 'double-boiling leaching', 'predicate_alias': 'P2', 'object': 'potato phosphorus content'},
        paper_domain='potato_composition_processing',
    ) is None
    assert _closed_endpoint_hygiene_issue(
        {'subject': 'leached potato snack', 'predicate_alias': 'P7', 'object': 'dietary phosphorus'},
        paper_domain='potato_composition_processing',
    ) is None


def test_classify_paper_domain_llm():
    from backend.domain.paper_domains import PAPER_DOMAIN_CLASSIFICATION_SCHEMA, classify_paper_domain_llm

    class RecordingClient:
        def __init__(self, response: dict):
            self.response = response
            self.calls = []
            self.contexts = []

        def set_request_context(self, ctx):
            self.contexts.append(ctx)

        def chat_json(self, system, user, **kwargs):
            self.calls.append((system, user, kwargs))
            kwargs['response_check'](self.response)
            return self.response

    client = RecordingClient({
        'paper_domain': 'potato_composition_processing',
        'confidence': 'high',
        'rationale': 'Study evaluates double-boiling mineral leaching and baked potato-yam snack formulation.',
    })
    domain, reason, rationale = classify_paper_domain_llm(
        client,
        Path('FoodResearch_2026_Low_Phosphorus_Leached_Potato_CKD.pdf'),
        title='Development of a low-potassium, low-phosphorus baked snack from leached starchy vegetables',
        section_headings=['Abstract', 'Materials and Methods', 'Discussion'],
        text_sample='Potato cubes were leached in warm water and boiled to reduce phosphorus.',
    )
    assert domain == 'potato_composition_processing'
    assert reason == 'llm_classified:high'
    assert 'leaching' in rationale
    assert len(client.calls) == 1
    assert client.calls[0][2]['json_schema'] == PAPER_DOMAIN_CLASSIFICATION_SCHEMA
    assert client.calls[0][2]['max_tokens'] >= 2048
    assert client.contexts == [
        {'stage': 'document_preparation', 'document': 'FoodResearch_2026_Low_Phosphorus_Leached_Potato_CKD.pdf'},
        None,
    ]

    # Explicit user domain bypasses LLM call
    client.calls.clear()
    explicit_domain, explicit_reason, explicit_rationale = classify_paper_domain_llm(
        client,
        Path('Any.pdf'),
        requested_domain='potato_human_health',
    )
    assert (explicit_domain, explicit_reason, explicit_rationale) == ('potato_human_health', 'user_selected', '')
    assert client.calls == []

    # Invalid domain from LLM fails response_check
    bad_client = RecordingClient({
        'paper_domain': 'open_world',
        'confidence': 'high',
        'rationale': 'Invalid domain test.',
    })
    with pytest.raises(ValueError, match='Unsupported paper_domain'):
        classify_paper_domain_llm(bad_client, Path('Any.pdf'), text_sample='Sample text')


def test_domain_mode_drops_redundant_relation_key_but_keeps_measured_comparison_rejected(tmp_path):
    reference = load_catalog()
    sentence = 'Potato starch consists of amylopectin and amylose.'
    item_with_relation = {
        'subject': 'potato starch',
        'predicate_alias': 'P7',
        'relation': 'has part',
        'object': 'amylopectin',
        'subject_anchor': 'Potato starch',
        'relation_anchor': 'consists of',
        'object_anchor': 'amylopectin',
        'evidence_sentence_ids': [1],
        'fcn_claim': {
            'claim_normalized': 'potato starch contains amylopectin',
            'claim_property': 'contains amylopectin',
            'claim_effect': '',
        },
    }
    (tmp_path / 'rel_ok').mkdir()
    _, (cands, rejected, _) = _run_mocked_extract(
        tmp_path / 'rel_ok', reference, sentence, item_with_relation, 'potato_human_health',
    )
    assert rejected == {}
    assert len(cands) == 1
    assert cands[0]['relation'] == 'has part'
    assert cands[0]['predicate_alias'] == 'P7'

    item_with_measured = {
        **item_with_relation,
        'measured_comparison': {
            'comparison_axis': 'group',
            'direction': 'higher',
            'statistical_significance': 'significant',
            'comparator_quote': '',
        },
    }
    (tmp_path / 'rel_bad').mkdir()
    _, (cands_bad, rejected_bad, _) = _run_mocked_extract(
        tmp_path / 'rel_bad', reference, sentence, item_with_measured, 'potato_human_health',
    )
    assert not cands_bad
    assert rejected_bad == {'invalid_finding_kind': 1}


def test_grounding_scope_profile_and_request_packet_domain_scope():
    from backend.domain.paper_domains import grounding_scope_profile
    from backend.stages.ontology_grounding.grounder import request_packet

    assert grounding_scope_profile(None) is None
    assert grounding_scope_profile('auto') is None
    for dom in PAPER_DOMAIN_IDS:
        prof = grounding_scope_profile(dom)
        assert prof['id'] == dom
        assert 'potato' in prof['crop'].casefold()
        assert prof['research_question']
        assert prof['scope_description']

    health_prof = grounding_scope_profile('potato_human_health')
    assert 'vitamin C' in health_prof['scope_description']
    assert 'potassium' in health_prof['scope_description']
    assert 'dietary fiber' in health_prof['scope_description']

    reference = load_catalog()
    inv = open_inventory()
    claim = {
        'candidate_id': 'c-vitc',
        'subject': 'potato',
        'relation': 'has part',
        'object': 'vitamin C',
        'predicate_alias': 'P7',
        'proposed_relation_iri': 'http://purl.obolibrary.org/obo/BFO_0000051',
        'qualifiers': {},
        'source_evidence_span': 'Potatoes contribute key nutrients to the diet including vitamin C.',
        'paper_domain': 'potato_human_health',
    }
    pkt_domain, _ = request_packet([claim], reference, inventory=inv, default_paper_domain='potato_human_health')
    assert pkt_domain['scope']['id'] == 'potato_human_health'
    assert 'vitamin C' in pkt_domain['scope']['scope_description']

    legacy_claim = {k: v for k, v in claim.items() if k != 'paper_domain'}
    pkt_legacy, _ = request_packet([legacy_claim], reference, inventory=inv, default_paper_domain=None)
    assert pkt_legacy['scope']['id'] == reference.profile['id']


def test_fcn_schema_descriptions_normalizer_and_grounding_alignment():
    from backend.stages.claim_extraction.contract import FCN_CLAIM_SCHEMA
    from backend.stages.ontology_grounding.contract import ENTITY_GROUNDING_INSTRUCTIONS

    expected_keys = {
        'claim_normalized', 'claim_property', 'claim_effect', 'claim_effect_type',
        'claim_mechanism', 'claim_condition', 'cultivar_or_variety', 'quantitative_value',
        'geographic_context', 'temporal_context', 'community_context',
    }
    assert set(FCN_CLAIM_SCHEMA['properties']) == expected_keys
    for removed in ('claim_text', 'claim_subject', 'claim_intent', 'claim_type', 'claim_uncertainty', 'cultural_context'):
        assert removed not in FCN_CLAIM_SCHEMA['properties']

    for prop_name, prop_schema in FCN_CLAIM_SCHEMA['properties'].items():
        assert prop_schema.get('description', '').strip(), f'{prop_name} missing description'

    reference = load_catalog()
    prompt = build_extraction_prompt(0, 'target_context', closed_relations=True, reference=reference, paper_domain='potato_human_health')
    assert '11 high-signal fields' in prompt
    assert 'cultivar_or_variety' in prompt
    assert 'quantitative_value' in prompt
    assert 'Return `""` when `claim_effect` is empty' in prompt

    # Does not double subject when already inside claim_normalized; strips meta-study placeholder conditions
    no_double = normalize_fcn_claim({
        'claim_normalized': 'boiled potato contains potassium',
        'claim_property': 'contains potassium',
        'claim_effect': '',
        'claim_effect_type': 'nutrition',
        'claim_condition': 'CKD patients',
        'community_context': 'CKD patients',
        'cultivar_or_variety': 'Kufri Pukhraj',
        'quantitative_value': '209 mg/100 g dry weight',
    }, {'subject': 'potato'})
    assert no_double['claim_normalized'] == 'boiled potato contains potassium'
    assert no_double['claim_effect_type'] == ''
    assert no_double['claim_condition'] == ''
    assert no_double['community_context'] == 'CKD patients'
    assert no_double['cultivar_or_variety'] == 'Kufri Pukhraj'
    assert no_double['quantitative_value'] == '209 mg/100 g dry weight'

    for noise in ('present study', 'in this study', 'reported value'):
        cleaned = normalize_fcn_claim({
            'claim_normalized': 'potato contains anthocyanins',
            'claim_property': 'contains anthocyanins',
            'claim_effect': '',
            'claim_condition': noise,
        }, {'subject': 'potato'})
        assert cleaned['claim_condition'] == ''

    # Still prepends omitted subjects from candidate.subject
    prepended = normalize_fcn_claim({
        'claim_normalized': 'contributes to daily phosphorus intake',
        'claim_property': 'contributes to daily phosphorus intake',
        'claim_effect': '',
    }, {'subject': 'potato'})
    assert prepended['claim_normalized'] == 'potato contributes to daily phosphorus intake'

    # Grounding instructions do not recommend dropped OBA, HP, PR, or NCBITaxon
    for dropped in ('`OBA`', '`HP`', '`PR`', 'NCBITaxon'):
        assert dropped not in ENTITY_GROUNDING_INSTRUCTIONS
    assert '`CMO`' in ENTITY_GROUNDING_INSTRUCTIONS
    assert '`MONDO`' in ENTITY_GROUNDING_INSTRUCTIONS


def test_domain_few_shot_examples_match_domain_schema():
    from backend.stages.claim_extraction.domain_prompts import _DOMAIN_FEW_SHOT_EXAMPLES

    reference = load_catalog()
    for dom in PAPER_DOMAIN_IDS:
        prompt = build_extraction_prompt(0, 'target_context', closed_relations=True, reference=reference, paper_domain=dom)
        assert '# WORKED FEW-SHOT EXAMPLE' in prompt
        block = _DOMAIN_FEW_SHOT_EXAMPLES[dom]
        json_text = block.split('```json', 1)[1].split('```', 1)[0].strip()
        parsed = json.loads(json_text)
        validate_schema(parsed, DOMAIN_CLOSED_EXTRACTION_RESPONSE_SCHEMA)
        assert len(parsed['claims']) == 2
        for c in parsed['claims']:
            norm = normalize_fcn_claim(c['fcn_claim'], c)
            assert norm is not None
            assert norm['claim_normalized'] == c['fcn_claim']['claim_normalized']


def test_fix1_prompts_enforce_short_core_entities_and_process_p1_p2_subjects():
    reference = load_catalog()
    soil = build_extraction_prompt(0, 'target_context', closed_relations=True, reference=reference, paper_domain='indian_soil_agronomy')
    comp = build_extraction_prompt(0, 'target_context', closed_relations=True, reference=reference, paper_domain='potato_composition_processing')
    health = build_extraction_prompt(0, 'target_context', closed_relations=True, reference=reference, paper_domain='potato_human_health')

    for prompt in (soil, comp, health):
        assert '1 to 3 words ideal' in prompt
        assert 'MUST be a process phrase' in prompt
        assert 'ONLY in `fcn_claim.cultivar_or_variety`' in prompt
        assert 'ONLY in `fcn_claim.claim_condition`' in prompt

    assert '"subject": "boiled potato"' not in comp
    assert '"claim_condition": "boiled"' in comp
    assert '"object": "potato vitamin C content"' not in comp
    assert '"object": "vitamin C concentration"' in comp
    assert '"object": "postprandial blood glucose"' not in health
    assert '"object": "blood glucose level"' in health
    assert 'potato resistant starch intake' not in health
    assert 'rather than `"X consumption"` / `"X intake"`' in health
    assert 'rather than `"X risk"`' in health

    # Verify Bug 1 CDNO concentration retrieval for clean "<nutrient> concentration" and "<crop> <nutrient> concentration"
    inv = open_inventory()
    comp_sources = allowed_ontology_sources('potato_composition_processing')
    asc_hits = inv.candidates(
        reference,
        'potato ascorbic acid concentration',
        'characteristic',
        'Boiling reduced potato ascorbic acid concentration by 25%.',
        (),
        allowed_sources=comp_sources,
    )
    assert any(h.get('iri', '').endswith('CDNO_0200430') for h in asc_hits)
    vitc_hits = inv.candidates(
        reference,
        'vitamin C concentration',
        'characteristic',
        'Boiling reduced vitamin C concentration in potato.',
        (),
        allowed_sources=comp_sources,
    )
    assert any(h.get('iri', '').endswith('CDNO_0200192') for h in vitc_hits)
    iron_hits = inv.candidates(
        reference,
        'millet iron content',
        'characteristic',
        'Germination increased millet iron content.',
        (),
        allowed_sources=comp_sources,
    )
    assert any(h.get('iri', '').endswith(('CDNO_0200651', 'TO_0020089')) for h in iron_hits)


def test_fix4_domain_association_p3_p7_process_and_negative_cue_guards(tmp_path):
    reference = load_catalog()

    # Bug 1 (P5): clinical/nutrition associations pass in domain mode; negated associations still reject.
    assoc_cases = [
        (
            'Observational studies show potato consumption was significantly associated with type 2 diabetes risk.',
            {
                'subject': 'potato consumption', 'predicate_alias': 'P5', 'object': 'type 2 diabetes risk',
                'subject_anchor': 'potato consumption', 'relation_anchor': 'was significantly associated with',
                'object_anchor': 'type 2 diabetes risk', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'potato consumption is associated with type 2 diabetes risk',
                              'claim_property': '', 'claim_effect': 'associated with type 2 diabetes risk',
                              'claim_effect_type': 'metabolism'},
            },
            'potato_human_health', True,
        ),
        (
            'High potassium potato intake showed a positive association between potato intake and hypertension.',
            {
                'subject': 'potato intake', 'predicate_alias': 'P5', 'object': 'hypertension',
                'subject_anchor': 'potato intake', 'relation_anchor': 'positive association between',
                'object_anchor': 'hypertension', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'potato intake is associated with hypertension',
                              'claim_property': '', 'claim_effect': 'associated with hypertension',
                              'claim_effect_type': 'cardiovascular'},
            },
            'potato_human_health', True,
        ),
        (
            'Potato consumption showed no significant association with weight gain.',
            {
                'subject': 'potato consumption', 'predicate_alias': 'P5', 'object': 'weight gain',
                'subject_anchor': 'potato consumption', 'relation_anchor': 'no significant association with',
                'object_anchor': 'weight gain', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'potato consumption is not associated with weight gain',
                              'claim_property': '', 'claim_effect': ''},
            },
            'potato_human_health', False,
        ),
        # Bug 2 (P3): neutral causal verb 'influences' passes in domain mode without literal 'causally'.
        (
            'SBE2 influences potato tuber amylose level in edited potato tubers.',
            {
                'subject': 'SBE2', 'predicate_alias': 'P3', 'object': 'potato tuber amylose level',
                'subject_anchor': 'SBE2', 'relation_anchor': 'influences',
                'object_anchor': 'potato tuber amylose level', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'sbe2 influences potato tuber amylose level',
                              'claim_property': '', 'claim_effect': 'influences potato tuber amylose level',
                              'claim_effect_type': 'processing'},
            },
            'potato_composition_processing', True,
        ),
        # Bug 3 (P7): natural English composition order ('quercetin found in highest amounts in russet potatoes').
        (
            'Quercetin is found in highest amounts in russet potatoes.',
            {
                'subject': 'potato', 'predicate_alias': 'P7', 'object': 'quercetin',
                'subject_anchor': 'russet potatoes', 'relation_anchor': 'found in highest amounts in',
                'object_anchor': 'Quercetin', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'potato contains quercetin',
                              'claim_property': 'contains quercetin', 'claim_effect': '',
                              'cultivar_or_variety': 'russet'},
            },
            'potato_human_health', True,
        ),
        # Bug 4 & 5: process subjects (microwaving, targeted mutagenesis) + negative cues (loss of, removes).
        (
            'Boiling causes negligible loss of potato zinc content.',
            {
                'subject': 'boiling', 'predicate_alias': 'P2', 'object': 'potato zinc content',
                'subject_anchor': 'Boiling', 'relation_anchor': 'loss of',
                'object_anchor': 'potato zinc content', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'boiling reduces potato zinc content',
                              'claim_property': '', 'claim_effect': 'reduces potato zinc content',
                              'claim_effect_type': 'processing'},
            },
            'potato_composition_processing', True,
        ),
        (
            'Microwaving reduces potato starch content during household cooking.',
            {
                'subject': 'microwaving', 'predicate_alias': 'P2', 'object': 'potato starch content',
                'subject_anchor': 'Microwaving', 'relation_anchor': 'reduces',
                'object_anchor': 'potato starch content', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'microwaving reduces potato starch content',
                              'claim_property': '', 'claim_effect': 'reduces potato starch content',
                              'claim_effect_type': 'processing'},
            },
            'potato_composition_processing', True,
        ),
        (
            'Targeted mutagenesis significantly increased potato resistant starch content.',
            {
                'subject': 'targeted mutagenesis', 'predicate_alias': 'P1', 'object': 'potato resistant starch content',
                'subject_anchor': 'Targeted mutagenesis', 'relation_anchor': 'significantly increased',
                'object_anchor': 'potato resistant starch content', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'targeted mutagenesis increases potato resistant starch content',
                              'claim_property': '', 'claim_effect': 'increases potato resistant starch content',
                              'claim_effect_type': 'processing'},
            },
            'potato_composition_processing', True,
        ),
        (
            'Peeling removes nearly all of the potato glycoalkaloid content.',
            {
                'subject': 'peeling', 'predicate_alias': 'P2', 'object': 'potato glycoalkaloid content',
                'subject_anchor': 'Peeling', 'relation_anchor': 'removes',
                'object_anchor': 'potato glycoalkaloid content', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'peeling reduces potato glycoalkaloid content',
                              'claim_property': '', 'claim_effect': 'reduces potato glycoalkaloid content',
                              'claim_effect_type': 'processing'},
            },
            'potato_human_health', True,
        ),
    ]

    for idx, (sent, item, dom, should_pass) in enumerate(assoc_cases):
        sub = tmp_path / f'fix4_{idx}'
        sub.mkdir()
        _, (cands, rejected, _) = _run_mocked_extract(sub, reference, sent, item, dom)
        if should_pass:
            assert len(cands) == 1, f'Case {idx} rejected unexpectedly: {rejected}'
            assert not rejected
        else:
            assert not cands, f'Case {idx} should have been rejected'


def test_pilot_bug_fixes_anchoring_epidemiology_process_and_dietary_minerals(tmp_path):
    from backend.stages.claim_extraction.anchoring import endpoint_anchor
    from backend.ontology.property_types import BFO_CONTINUANT, BFO_MATERIAL_ENTITY

    # Bug 1: Canonical surface anchoring accepts cross-sentence context, standard chemical symbols, and domain heads.
    assert endpoint_anchor(
        'Indian vegetarian diet',
        'vegetarianism',
        [
            'We evaluated vegetarian diets across four regions of India.',
            'Overall vegetarianism showed a favorable lipid profile.',
        ],
        allow_canonical=True,
    )[1] == 'canonical_anchored'
    assert endpoint_anchor(
        'sodium iron EDTA fortification',
        'Fortification with NaFeEDTA',
        ['Fortification with NaFeEDTA improved iron bioaccessibility in lentil meals.'],
        allow_canonical=True,
    )[1] == 'canonical_anchored'
    assert endpoint_anchor(
        'nitrogen application',
        'Fertilizer N (120 kg N ha -1)',
        ['Fertilizer N (120 kg N ha -1) was applied under conservation tillage.'],
        allow_canonical=True,
    )[1] == 'canonical_anchored'
    assert endpoint_anchor(
        'crop residue retention',
        'residue of both crops was retained',
        ['Under zero tillage, residue of both crops was retained on the soil surface.'],
        allow_canonical=True,
    )[1] == 'canonical_anchored'

    # Bug 2: Statistically supported regression P5 associations & valid process nouns pass; bare comparisons still reject.
    reference = load_catalog()
    pilot_cases = [
        (
            'In multivariate analysis, vegetarians had lower levels of total cholesterol (b = -0.1 mmol/L, p = 0.006) and lower DBP (p = 0.02).',
            {
                'subject': 'vegetarian diet', 'predicate_alias': 'P5', 'object': 'total cholesterol',
                'subject_anchor': 'vegetarians', 'relation_anchor': 'had lower levels of',
                'object_anchor': 'total cholesterol', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'vegetarian diet correlates with lower total cholesterol',
                              'claim_property': '', 'claim_effect': 'lower total cholesterol',
                              'claim_effect_type': 'metabolism', 'quantitative_value': 'p = 0.006'},
            },
            'potato_human_health', True,
        ),
        (
            'In multivariate analysis, vegetarians had lower levels of total cholesterol (b = -0.1 mmol/L, p = 0.006) and lower DBP (p = 0.02).',
            {
                'subject': 'vegetarian diet', 'predicate_alias': 'P5', 'object': 'diastolic blood pressure',
                'subject_anchor': 'vegetarians', 'relation_anchor': 'lower DBP',
                'object_anchor': 'DBP', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'vegetarian diet correlates with lower diastolic blood pressure',
                              'claim_property': '', 'claim_effect': 'lower diastolic blood pressure',
                              'claim_effect_type': 'cardiovascular', 'quantitative_value': 'p = 0.02'},
            },
            'potato_human_health', True,
        ),
        (
            'Vegetarian diet had a lower likelihood of diabetes compared with non-vegetarian diet (OR = 0.65, p < 0.01).',
            {
                'subject': 'vegetarian diet', 'predicate_alias': 'P5', 'object': 'diabetes',
                'subject_anchor': 'Vegetarian diet', 'relation_anchor': 'had a lower likelihood of',
                'object_anchor': 'diabetes', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'vegetarian diet correlates with lower likelihood of diabetes',
                              'claim_property': '', 'claim_effect': 'lower likelihood of diabetes',
                              'claim_effect_type': 'metabolism', 'quantitative_value': 'p < 0.01'},
            },
            'potato_human_health', True,
        ),
        (
            'Group A had 12% lower phosphorus content than Group B.',
            {
                'subject': 'Group A', 'predicate_alias': 'P5', 'object': 'phosphorus content',
                'subject_anchor': 'Group A', 'relation_anchor': 'had 12% lower',
                'object_anchor': 'phosphorus content', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'group a had lower phosphorus content',
                              'claim_property': '', 'claim_effect': 'lower phosphorus content'},
            },
            'potato_human_health', False,
        ),
        (
            'Crop residue burning causes loss of soil fertility in rice-wheat systems.',
            {
                'subject': 'crop residue burning', 'predicate_alias': 'P2', 'object': 'soil fertility',
                'subject_anchor': 'Crop residue burning', 'relation_anchor': 'causes loss of',
                'object_anchor': 'soil fertility', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'crop residue burning decreases soil fertility',
                              'claim_property': '', 'claim_effect': 'decreases soil fertility',
                              'claim_effect_type': 'soil'},
            },
            'indian_soil_agronomy', True,
        ),
        (
            'Crop residue management resulted in soil organic carbon values that were significantly higher than under burning.',
            {
                'subject': 'crop residue management', 'predicate_alias': 'P1', 'object': 'soil organic carbon',
                'subject_anchor': 'Crop residue management', 'relation_anchor': 'were significantly higher than',
                'object_anchor': 'soil organic carbon', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'crop residue management increases soil organic carbon',
                              'claim_property': '', 'claim_effect': 'increases soil organic carbon',
                              'claim_effect_type': 'soil'},
            },
            'indian_soil_agronomy', True,
        ),
        (
            'Lentil fortification caused phytic acid concentration to be significantly (p <= 0.001) lower compared with unfortified dal.',
            {
                'subject': 'lentil fortification', 'predicate_alias': 'P2', 'object': 'phytic acid concentration',
                'subject_anchor': 'Lentil fortification', 'relation_anchor': 'significantly (p <= 0.001) lower',
                'object_anchor': 'phytic acid concentration', 'evidence_sentence_ids': [1],
                'fcn_claim': {'claim_normalized': 'lentil fortification decreases phytic acid concentration',
                              'claim_property': '', 'claim_effect': 'decreases phytic acid concentration',
                              'claim_condition': 'compared with unfortified dal',
                              'claim_effect_type': 'processing'},
            },
            'potato_composition_processing', True,
        ),
    ]
    for idx, (sent, item, dom, should_pass) in enumerate(pilot_cases):
        sub = tmp_path / f'pilot_fix_{idx}'
        sub.mkdir()
        _, (cands, rejected, _) = _run_mocked_extract(sub, reference, sent, item, dom)
        if should_pass:
            assert len(cands) == 1, f'Pilot case {idx} rejected unexpectedly: {rejected}'
            assert not rejected
        else:
            assert not cands, f'Pilot case {idx} should have been rejected'

    # Bug 3: Generalized CDNO dietary mineral retrieval for P7 (has part) continuant endpoints.
    inv = open_inventory()
    comp_sources = allowed_ontology_sources('potato_composition_processing')
    for mineral_phrase in ('iron', 'non-heme iron'):
        hits = inv.candidates(
            reference,
            mineral_phrase,
            'nutrient',
            'Lentil dal provides dietary iron and non-heme iron.',
            (),
            required_ancestors=(BFO_CONTINUANT, BFO_MATERIAL_ENTITY),
            allowed_sources=comp_sources,
        )
        assert any(h.get('iri', '').endswith('CDNO_0000026') for h in hits)


def test_three_layer_endpoint_hygiene_filters_and_llm_reviewer():
    from backend.stages.claim_extraction.domain_prompts import build_standalone_domain_prompt
    from backend.stages.claim_extraction.extractor import _closed_endpoint_hygiene_issue
    from backend.stages.claim_extraction.hygiene_review import HYGIENE_REVIEW_SYSTEM, review_extracted_endpoint_hygiene

    assert 'NEVER drop a claim merely because its subject is a clean process or treatment noun' in HYGIENE_REVIEW_SYSTEM
    assert 'lentil fortification' in HYGIENE_REVIEW_SYSTEM
    assert 'germination' in HYGIENE_REVIEW_SYSTEM

    # Layer 1 prompt includes hygiene exclusions
    soil_prompt = build_standalone_domain_prompt('indian_soil_agronomy')
    assert 'soil physicochemical properties' in soil_prompt
    assert 'increasing X' in soil_prompt

    # Layer 2 deterministic gate blocks noisy endpoints and preserves clean clinical/soil terms
    noisy_cases = [
        ('increasing rice amount', 'phytic acid concentration', 'potato_composition_processing'),
        ('reduction in phytic acid concentration', 'phytic acid to iron molar ratio', 'potato_composition_processing'),
        ('low iron bioavailability', 'iron deficiency', 'potato_composition_processing'),
        ('crop residue retention/incorporation', 'available soil nitrogen', 'indian_soil_agronomy'),
        ('conservation tillage', 'soil properties', 'indian_soil_agronomy'),
        ('conservation tillage', 'soil physicochemical properties', 'indian_soil_agronomy'),
        ('antinutritional factors', 'iron concentration', 'potato_composition_processing'),
    ]
    for subj, obj, dom in noisy_cases:
        assert _closed_endpoint_hygiene_issue({'subject': subj, 'object': obj, 'predicate_alias': 'P2'}, paper_domain=dom) is not None

    clean_cases = [
        ('vegetarian diet', 'low density lipoprotein level', 'potato_human_health'),
        ('vegetarian diet', 'low-density lipoprotein cholesterol level', 'potato_human_health'),
        ('high-carbohydrate diet', 'blood glucose level', 'potato_human_health'),
        ('crop residue burning', 'soil fertility', 'indian_soil_agronomy'),
        ('conservation tillage', 'soil enzyme properties', 'indian_soil_agronomy'),
        ('lentil', 'iron concentration', 'potato_composition_processing'),
    ]
    for subj, obj, dom in clean_cases:
        assert _closed_endpoint_hygiene_issue({'subject': subj, 'object': obj, 'predicate_alias': 'P5'}, paper_domain=dom) is None

    # Layer 3 LLM hygiene reviewer drops only flagged claims and safely falls back on error
    cands = [
        {'candidate_id': 'c1', 'subject': 'lentil', 'relation': 'has part', 'object': 'phytic acid', 'fcn_claim': {'claim_condition': ''}},
        {'candidate_id': 'c2', 'subject': 'lentil dal', 'relation': 'has part', 'object': 'deionized water', 'fcn_claim': {'claim_condition': 'recipe'}},
        {'candidate_id': 'c3', 'subject': 'hotchpotch', 'relation': 'has part', 'object': 'lentil', 'fcn_claim': {'claim_condition': ''}},
    ]

    class MockHygieneClient:
        def chat_json(self, system, user, **kwargs):
            ans = {'drops': [
                {'id': 'C2', 'reason': 'Lab reagent/water filler in object.'},
                {'id': 'C3', 'reason': 'Generic dish name hotchpotch.'},
            ]}
            kwargs['response_check'](ans)
            return ans

    logs = []
    kept, dropped = review_extracted_endpoint_hygiene(
        cands, MockHygieneClient(), 'potato_composition_processing', lambda lvl, msg: logs.append((lvl, msg)),
    )
    assert [c['candidate_id'] for c in kept] == ['c1']
    assert len(dropped) == 2
    assert all(d['reason'] == 'llm_endpoint_hygiene_rejected' for d in dropped)
    assert dropped[0]['proposed_claim']['candidate_id'] == 'c2'

    class FailingClient:
        def chat_json(self, *a, **kw):
            raise RuntimeError('Simulated timeout')

    kept_fb, dropped_fb = review_extracted_endpoint_hygiene(
        cands, FailingClient(), 'potato_composition_processing', lambda lvl, msg: logs.append((lvl, msg)),
    )
    assert len(kept_fb) == 3 and dropped_fb == []
    assert any(lvl == 'warning' and 'Simulated timeout' in msg for lvl, msg in logs)


def test_new_indian_and_gap_ontologies_retrieve_exact_hits():
    from backend.domain.paper_domains import active_core_ontology_sources

    reference = load_catalog()
    inv = open_inventory()
    allowed = active_core_ontology_sources()

    expected = [
        ('pakhoi', 'ISCH:0000001'),
        ('idli', 'ISCH:0000002'),
        ('germination', 'TFO:c_R9bTIB'),
        ('sprouting', 'AGROVOC:c_15923'),
        ('biochar application', 'ISCH:0000049'),
        ('glycemic index', 'TFO:c_hBwbqq'),
        ('iron bioavailability', 'ISCH:0000066'),
        ('cow dung application', 'ISCH:0000050'),
        ('nutrient use efficiency', 'AGROVOC:c_1e66facd'),
        ('soaking', 'TFO:c_CCcwJk'),
        ('malting', 'AGROVOC:c_12355'),
    ]
    for term, expected_curie in expected:
        hits = inv.candidates(
            reference, term, '', f'{term} is studied in Indian food and agronomy.', (), allowed_sources=allowed,
        )
        curies = {inv._curie(h.get('iri', '')) for h in hits}
        assert expected_curie in curies, f"Expected {expected_curie} for '{term}', got {sorted(curies)[:6]}"
