"""Unit and integration tests for SKOS canonical entity registry, entity-first waves, and core-phrase retrieval."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backend.domain.paper_domains import allowed_ontology_sources, domain_ontology_priority
from backend.ontology.catalog import RESOURCE_DIR, Catalog, catalog as load_catalog
from backend.ontology.inventory import _core_phrase_queries, open_inventory
from backend.ontology.property_types import BFO_MATERIAL_ENTITY, BFO_PROCESS
from backend.ontology.registry import entity_registry
from backend.stages.claim_extraction.contract import (
    CLOSED_EXTRACTION_CONTRACT_VERSION,
    CLOSED_PREDICATE_SET_VERSION,
)
from backend.stages.claim_extraction.domain_prompts import build_standalone_domain_prompt
from backend.stages.ontology_grounding.canonical_registry import (
    CanonicalEntityRegistry,
    normalize_entity_label,
)
from backend.stages.ontology_grounding.grounder import ground_claims

OBO = 'http://purl.obolibrary.org/obo/'
POTATO_IRI = OBO + 'FOODON_03315354'
POTATO_STARCH_IRI = OBO + 'FOODON_03307543'
POTATO_STARCH_CHEBI_IRI = OBO + 'CHEBI_753597'
DIETARY_PHOSPHORUS_IRI = OBO + 'CDNO_0000018'
DIETARY_FIBER_IRI = OBO + 'CDNO_0000001'
DIETARY_POTASSIUM_IRI = OBO + 'CDNO_0000017'
RESISTANT_STARCH_IRI = OBO + 'FOODON_00003425'
PLANT_FOOD_IRI = OBO + 'FOODON_00001015'
PECO_BACTERIAL_IRI = OBO + 'PECO_0007246'


def _make_catalog():
    ref = Catalog(RESOURCE_DIR)
    # Seed lightweight established-ontology classes for offline entity-first grounder tests.
    seeded = {
        POTATO_IRI: {
            'iri': POTATO_IRI,
            'id': 'FOODON:03315354',
            'label': 'potato',
            'kind': 'class',
            'source': 'foodon.owl',
            'exact_synonyms': ['white potato (exact)', 'Irish potato (exact)', 'Solanum tuberosum (exact)'],
            'parents': [OBO + 'FOODON_00002403', BFO_MATERIAL_ENTITY],
            'deprecated': False,
            'selectable': True,
            'origin': 'established_ontology',
        },
        POTATO_STARCH_IRI: {
            'iri': POTATO_STARCH_IRI,
            'id': 'FOODON:03307543',
            'label': 'potato starch',
            'kind': 'class',
            'source': 'foodon.owl',
            'exact_synonyms': ['solanum tuberosum starch (exact)'],
            'parents': [OBO + 'FOODON_00002403', BFO_MATERIAL_ENTITY],
            'deprecated': False,
            'selectable': True,
            'origin': 'established_ontology',
        },
        POTATO_STARCH_CHEBI_IRI: {
            'iri': POTATO_STARCH_CHEBI_IRI,
            'id': 'CHEBI:753597',
            'label': 'potato starch',
            'kind': 'class',
            'source': 'chebi.owl.gz',
            'exact_synonyms': [],
            'parents': [OBO + 'CHEBI_24431', BFO_MATERIAL_ENTITY],
            'deprecated': False,
            'selectable': True,
            'origin': 'established_ontology',
        },
        DIETARY_PHOSPHORUS_IRI: {
            'iri': DIETARY_PHOSPHORUS_IRI,
            'id': 'CDNO:0000018',
            'label': 'dietary phosphorus',
            'kind': 'class',
            'source': 'cdno.owl',
            'exact_synonyms': ['phosphorus nutrient (exact)'],
            'parents': [OBO + 'CHEBI_24431', BFO_MATERIAL_ENTITY],
            'deprecated': False,
            'selectable': True,
            'origin': 'established_ontology',
        },
        DIETARY_FIBER_IRI: {
            'iri': DIETARY_FIBER_IRI,
            'id': 'CDNO:0000001',
            'label': 'dietary fiber',
            'kind': 'class',
            'source': 'cdno.owl',
            'exact_synonyms': ['dietary fibre (exact)'],
            'parents': [OBO + 'CHEBI_24431', BFO_MATERIAL_ENTITY],
            'deprecated': False,
            'selectable': True,
            'origin': 'established_ontology',
        },
        DIETARY_POTASSIUM_IRI: {
            'iri': DIETARY_POTASSIUM_IRI,
            'id': 'CDNO:0000017',
            'label': 'dietary potassium',
            'kind': 'class',
            'source': 'cdno.owl',
            'exact_synonyms': [],
            'parents': [OBO + 'CHEBI_24431', BFO_MATERIAL_ENTITY],
            'deprecated': False,
            'selectable': True,
            'origin': 'established_ontology',
        },
        PLANT_FOOD_IRI: {
            'iri': PLANT_FOOD_IRI,
            'id': 'FOODON:00001015',
            'label': 'plant food product',
            'kind': 'class',
            'source': 'foodon.owl',
            'exact_synonyms': [],
            'parents': [OBO + 'FOODON_00002403', BFO_MATERIAL_ENTITY],
            'deprecated': False,
            'selectable': True,
            'origin': 'established_ontology',
        },
        PECO_BACTERIAL_IRI: {
            'iri': PECO_BACTERIAL_IRI,
            'id': 'PECO:0007246',
            'label': 'bacterial plant exposure',
            'kind': 'class',
            'source': 'peco.owl',
            'exact_synonyms': [],
            'parents': [OBO + 'PECO_0001001', BFO_PROCESS],
            'deprecated': False,
            'selectable': True,
            'origin': 'established_ontology',
        },
    }
    for iri, term in seeded.items():
        ref.terms[iri] = term
        if iri not in ref.profile['allowed_classes']:
            ref.profile['allowed_classes'].append(iri)
    return ref


def _entity_claim(
    cid,
    *,
    subject,
    obj,
    subject_mention=None,
    object_mention=None,
    doc='paper1',
    domain='potato_composition_processing',
    predicate_alias='P7',
    relation='has part',
    relation_iri=OBO + 'BFO_0000051',
    relation_id='BFO:0000051',
):
    return {
        'candidate_id': cid,
        'subject': subject,
        'relation': relation,
        'object': obj,
        'subject_source_mention': subject_mention or subject,
        'object_source_mention': object_mention or obj,
        'predicate_alias': predicate_alias,
        'proposed_relation_iri': relation_iri,
        'proposed_relation_id': relation_id,
        'proposed_relation_mapping': 'exact',
        'predicate_set_version': CLOSED_PREDICATE_SET_VERSION,
        'extraction_contract_version': CLOSED_EXTRACTION_CONTRACT_VERSION,
        'paper_domain': domain,
        'source_document_id': doc,
        'source_packet_number': 1,
        'source_evidence_sentence_numbers': [1],
        'source_evidence_span': f'{subject} {relation} {obj}.',
        'qualifiers': {},
    }


class _EntityOnlyGrounder:
    model = 'offline-entity-grounder'

    def __init__(self, split_on_second_starch=True):
        self.calls = []
        self.starch_calls = 0
        self.split_on_second_starch = split_on_second_starch
        self.settings = SimpleNamespace(
            task_thinking={'pathway_assembly': False},
            pathway_assembly_input_characters=140000,
            ontology_grounding_output_format='json',
        )

    def chat_json(self, system, user, **kwargs):
        data = json.loads(user)
        self.calls.append(data)
        answer = {'results': []}
        for key, claim in data['claims'].items():
            row = {
                'claim_id': key,
                'scope': 'in_scope',
                'scope_reason': 'Potato composition claim is in scope.',
                'subject_denotation': 'concept',
                'object_denotation': 'concept',
            }
            for role in ('subject', 'object'):
                mention = claim[role].casefold()
                candidates = claim.get(role + '_candidates', list(data['terms']))
                if mention == 'potato starch':
                    if len(candidates) > 1:
                        self.starch_calls += 1
                    want_chebi = self.split_on_second_starch and self.starch_calls >= 2
                    choice = next(
                        (a for a in candidates
                         if data['terms'][a]['label'].casefold() == 'potato starch'
                         and (not data['terms'][a].get('exact_synonyms') if want_chebi else bool(data['terms'][a].get('exact_synonyms')))),
                        None,
                    )
                    if choice is None:
                        choice = next((a for a in candidates if data['terms'][a]['label'].casefold() == 'potato starch'), None)
                    row[role] = {'term': choice, 'mapping': 'exact' if choice else 'unresolved', 'reason': 'Matched potato starch class.'}
                elif mention in {'special heirloom potato dish', 'custom potato cultivar'}:
                    choice = next(
                        (a for a in candidates if data['terms'][a].get('iri') == PLANT_FOOD_IRI or data['terms'][a].get('id') == 'FOODON:00001015'),
                        None,
                    )
                    row[role] = {'term': choice, 'mapping': 'broader' if choice else 'unresolved', 'reason': 'Broader plant food parent.'}
                else:
                    choice = next(
                        (a for a in candidates if data['terms'][a]['label'].casefold() == mention),
                        None,
                    )
                    if not choice:
                        choice = next(
                            (a for a in candidates if mention in {
                                normalize_entity_label(s.replace('(exact)', '').strip())
                                for s in data['terms'][a].get('exact_synonyms', [])
                            }),
                            None,
                        )
                    row[role] = {'term': choice, 'mapping': 'exact' if choice else 'unresolved', 'reason': 'Exact label match.'}
            answer['results'].append(row)
        kwargs['response_check'](answer)
        return answer


def test_skos_registry_auto_builds_and_preserves_overrides(tmp_path):
    ref = _make_catalog()
    reg_path = tmp_path / 'entity_registry.json'
    assert not reg_path.exists()

    reg = CanonicalEntityRegistry.load(reg_path)
    recorded = reg.record(
        'potato_composition_processing',
        'potatoes',
        {'iri': POTATO_IRI, 'mapping': 'exact', 'denotation': 'concept', 'verified_ancestor_iris': [POTATO_IRI, BFO_MATERIAL_ENTITY]},
        catalog=ref,
        document_key='PaperA',
        source_mention='White potatoes',
    )
    reg.save()
    assert reg_path.is_file()
    assert recorded['prefLabel'] == 'potato'
    assert 'white potato' in recorded['altLabels']
    assert 'White potatoes' in recorded['hiddenLabels']
    assert 'potatoes' in recorded['hiddenLabels']

    # Reload from disk and verify synonym/plural lookup hits the single canonical node.
    reloaded = CanonicalEntityRegistry.load(reg_path)
    hit = reloaded.lookup(
        'potato_composition_processing',
        'white potatoes',
        required_ancestors=(BFO_MATERIAL_ENTITY,),
        allowed_sources=allowed_ontology_sources('potato_composition_processing'),
        source_priority=domain_ontology_priority('potato_composition_processing'),
    )
    assert hit is not None
    assert hit['iri'] == POTATO_IRI
    assert hit['prefLabel'] == 'potato'

    # Manual override stays protected from automated overwrites.
    key = f'potato_composition_processing|{POTATO_IRI}'
    reloaded.data['entries'][key]['manual_override'] = True
    reloaded.record(
        'potato_composition_processing',
        'spuds',
        {'iri': POTATO_IRI, 'mapping': 'exact', 'denotation': 'concept'},
        catalog=ref,
        document_key='PaperB',
    )
    assert reloaded.data['entries'][key]['manual_override'] is True
    assert 'spuds' in reloaded.data['entries'][key]['hiddenLabels']


def test_skos_registry_bfo_type_safety_and_broader_isolation():
    ref = _make_catalog()
    reg = CanonicalEntityRegistry('unused.json')

    # Record a process entity under P1/P11 BFO_PROCESS bucket.
    reg.record(
        'indian_soil_agronomy',
        'bacterial treatment',
        {'iri': PECO_BACTERIAL_IRI, 'mapping': 'exact', 'denotation': 'concept', 'verified_ancestor_iris': [PECO_BACTERIAL_IRI, BFO_PROCESS]},
        catalog=ref,
        document_key='SoilPaper',
    )
    assert reg.lookup('indian_soil_agronomy', 'bacterial treatment', required_ancestors=(BFO_PROCESS,)) is not None
    # Material-only predicate cannot reuse a process-only node.
    assert reg.lookup('indian_soil_agronomy', 'bacterial treatment', required_ancestors=(BFO_MATERIAL_ENTITY,)) is None

    # Record a broader phrase; must match only the identical normalized phrase, never a different phrase.
    reg.record(
        'potato_composition_processing',
        'special heirloom potato dish',
        {
            'iri': PLANT_FOOD_IRI,
            'mapping': 'broader',
            'denotation': 'concept',
            'reason': 'Subsumed under plant food product.',
            'verified_ancestor_iris': [PLANT_FOOD_IRI, BFO_MATERIAL_ENTITY],
        },
        catalog=ref,
        document_key='PaperA',
        required_ancestors=(BFO_MATERIAL_ENTITY,),
    )
    assert reg.lookup('potato_composition_processing', 'special heirloom potato dish', required_ancestors=(BFO_MATERIAL_ENTITY,))['mapping'] == 'broader'
    assert reg.lookup('potato_composition_processing', 'completely different potato recipe', required_ancestors=(BFO_MATERIAL_ENTITY,)) is None


def test_entity_first_waves_eliminate_same_paper_splits_and_reuse_cross_paper(tmp_path):
    ref = _make_catalog()
    reg_path = tmp_path / 'entity_registry.json'
    paper1_dir = tmp_path / 'paper1'
    paper1_dir.mkdir()

    # Three claims inside Paper 1 all share `potato starch` (even though mock LLM tries to split on call #2!).
    claims_p1 = [
        _entity_claim('c1', subject='potato starch', obj='dietary phosphorus'),
        _entity_claim('c2', subject='potato starch', obj='dietary fiber'),
        _entity_claim('c3', subject='potato starch', obj='dietary potassium'),
    ]
    client1 = _EntityOnlyGrounder(split_on_second_starch=True)
    rows1 = ground_claims(claims_p1, paper1_dir, ref, client1, batch_size=1, canonical_registry_path=reg_path)

    # Conflict-free waves ensure `potato starch` is grounded ONCE (call #1) and reused for c2 and c3!
    assert client1.starch_calls == 1
    assert len(client1.calls) == 3
    starch_iris = {r['bindings']['subject']['iri'] for r in rows1}
    assert starch_iris == {POTATO_STARCH_IRI}
    assert rows1[1]['bindings']['subject'].get('registry_reused') is True
    assert rows1[2]['bindings']['subject'].get('registry_reused') is True

    # Entity registry projection exposes SKOS fields automatically.
    reg_view = {e['iri']: e for e in entity_registry(rows1)}
    assert reg_view[POTATO_STARCH_IRI]['skos_pref_label'] == 'potato starch'
    assert 'solanum tuberosum starch' in reg_view[POTATO_STARCH_IRI]['skos_alt_labels']
    assert 'potato starch' in reg_view[POTATO_STARCH_IRI]['skos_hidden_labels']

    # Paper 1 also grounds `potato` -> FOODON_03315354 once; Paper 2 uses plurals/synonyms with ZERO LLM calls!
    paper1_potato_dir = tmp_path / 'paper1_potato'
    paper1_potato_dir.mkdir()
    ground_claims(
        [_entity_claim('p1_c', subject='potato', obj='dietary phosphorus')],
        paper1_potato_dir, ref, _EntityOnlyGrounder(), batch_size=1, canonical_registry_path=reg_path,
    )

    paper2_dir = tmp_path / 'paper2'
    paper2_dir.mkdir()
    claims_p2 = [
        _entity_claim('p2_c1', subject='white potatoes', subject_mention='White potatoes', obj='dietary phosphorus', doc='paper2'),
        _entity_claim('p2_c2', subject='potatoes', subject_mention='Potatoes', obj='dietary fiber', doc='paper2'),
        _entity_claim('p2_c3', subject='potato starch', obj='dietary potassium', doc='paper2'),
    ]
    client2 = _EntityOnlyGrounder(split_on_second_starch=True)
    rows2 = ground_claims(claims_p2, paper2_dir, ref, client2, batch_size=1, canonical_registry_path=reg_path)

    # Every single claim in Paper 2 resolved deterministically via SKOS registry with ZERO LLM calls!
    assert client2.calls == []
    assert rows2[0]['bindings']['subject']['iri'] == POTATO_IRI
    assert rows2[1]['bindings']['subject']['iri'] == POTATO_IRI
    assert rows2[2]['bindings']['subject']['iri'] == POTATO_STARCH_IRI
    assert all(r.get('canonical_registry_reuse') is True for r in rows2)

    persisted_reg = CanonicalEntityRegistry.load(reg_path)
    potato_entry = persisted_reg.data['entries'][f'potato_composition_processing|{POTATO_IRI}']
    hidden_lows = {s.casefold() for s in potato_entry['hiddenLabels']}
    assert {'potato', 'potatoes', 'white potatoes'} <= hidden_lows


def test_core_phrase_queries_and_live_sqlite_retrieval(monkeypatch):
    # Pure unit checks for generic multi-span core phrase decomposition.
    q_psb = _core_phrase_queries('liquid phosphate-solubilizing bacteria formulation application', wants_process=True)
    assert 'phosphate-solubilizing bacteria' in q_psb
    assert 'bacteria exposure' in q_psb
    assert 'formulation application' not in q_psb

    q_sugar = _core_phrase_queries('potato soluble sugar content')
    assert 'sugar content' in q_sugar
    assert 'content' not in q_sugar

    monkeypatch.setenv('HF_HUB_OFFLINE', '1')
    ref = load_catalog()
    inv = open_inventory()
    if inv.semantic_index() is None:
        pytest.skip('Local semantic index absent in this test environment')

    # Real SQLite + BGE check 1: long PSB phrase surfaces PECO_0007246 (bacterial plant exposure) in top 14.
    hits_psb = inv.candidates(
        ref,
        'liquid phosphate-solubilizing bacteria formulation application',
        '',
        'Liquid phosphate-solubilizing bacteria formulation application improved tuber yield.',
        (),
        required_ancestors=(BFO_PROCESS,),
        allowed_sources=allowed_ontology_sources('indian_soil_agronomy'),
        source_priority=domain_ontology_priority('indian_soil_agronomy'),
    )
    assert any(h['iri'] == PECO_BACTERIAL_IRI for h in hits_psb)

    # Real SQLite check 2: potato starch ranks FoodOn #1 ahead of ChEBI in composition domain.
    hits_starch = inv.candidates(
        ref,
        'potato starch',
        '',
        'Potato starch contributes digestible and resistant starch.',
        (),
        allowed_sources=allowed_ontology_sources('potato_composition_processing'),
        source_priority=domain_ontology_priority('potato_composition_processing'),
    )
    assert hits_starch
    assert hits_starch[0]['iri'] == POTATO_STARCH_IRI
    assert hits_starch[0]['source'] == 'foodon.owl'

    # Real SQLite check 3 (Fix 2A): bare 'starch' ranks CHEBI:28017 #1 ahead of FoodOn 'potato starch'.
    hits_bare_starch = inv.candidates(
        ref,
        'starch',
        '',
        'Potato tubers contain starch and protein.',
        (),
        allowed_sources=allowed_ontology_sources('potato_composition_processing'),
        source_priority=domain_ontology_priority('potato_composition_processing'),
    )
    assert hits_bare_starch
    assert hits_bare_starch[0]['iri'] == OBO + 'CHEBI_28017'

    # Real SQLite check 4 (Fix 2A): 'vitamins' ranks CDNO:0000014 #1 in both Soil and Composition domains.
    for dom in ('indian_soil_agronomy', 'potato_composition_processing'):
        hits_vit = inv.candidates(
            ref,
            'vitamins',
            '',
            'Potato tubers are rich in vitamins and minerals.',
            (),
            allowed_sources=allowed_ontology_sources(dom),
            source_priority=domain_ontology_priority(dom),
        )
        assert hits_vit, f'No candidates for vitamins in {dom}'
        assert hits_vit[0]['iri'] == OBO + 'CDNO_0000014', f'{dom} ranked {hits_vit[0]}'


def test_cross_domain_exact_skos_reuse_and_label_tier_tiebreak():
    ref = _make_catalog()
    cdno_vit = OBO + 'CDNO_0000014'
    chebi_micro = OBO + 'CHEBI_27027'
    ref.terms[cdno_vit] = {
        'iri': cdno_vit,
        'id': 'CDNO:0000014',
        'label': 'vitamin (molecular entity)',
        'kind': 'class',
        'source': 'cdno.owl',
        'exact_synonyms': ['vitamin (exact)'],
        'parents': [OBO + 'CHEBI_24431', BFO_MATERIAL_ENTITY],
        'deprecated': False,
        'selectable': True,
        'origin': 'established_ontology',
    }
    ref.terms[chebi_micro] = {
        'iri': chebi_micro,
        'id': 'CHEBI:27027',
        'label': 'micronutrient',
        'kind': 'class',
        'source': 'chebi.owl.gz',
        'exact_synonyms': [],
        'parents': [OBO + 'CHEBI_24431', BFO_MATERIAL_ENTITY],
        'deprecated': False,
        'selectable': True,
        'origin': 'established_ontology',
    }

    reg = CanonicalEntityRegistry('unused.json')
    # Composition domain has both an exact 'vitamin' (CDNO) and an altLabel alias via ChEBI micronutrient.
    reg.record(
        'potato_composition_processing',
        'vitamin (molecular entity)',
        {'iri': cdno_vit, 'mapping': 'exact', 'denotation': 'concept', 'verified_ancestor_iris': [cdno_vit, BFO_MATERIAL_ENTITY]},
        catalog=ref,
        document_key='CompPaper',
    )
    reg.record(
        'indian_soil_agronomy',
        'vitamins',
        {'iri': chebi_micro, 'mapping': 'broader', 'denotation': 'concept', 'verified_ancestor_iris': [chebi_micro, BFO_MATERIAL_ENTITY]},
        catalog=ref,
        document_key='SoilPaper',
        required_ancestors=(BFO_MATERIAL_ENTITY,),
    )
    # Cross-domain exact entry (CDNO vitamin via altLabel 'vitamin') must win ahead of same-domain broader (CHEBI micronutrient)!
    soil_hit = reg.lookup(
        'indian_soil_agronomy',
        'vitamins',
        required_ancestors=(BFO_MATERIAL_ENTITY,),
        allowed_sources=allowed_ontology_sources('indian_soil_agronomy'),
        source_priority=domain_ontology_priority('indian_soil_agronomy'),
    )
    assert soil_hit is not None
    assert soil_hit['iri'] == cdno_vit
    assert soil_hit['mapping'] == 'exact'

    # Within same domain, exact prefLabel match (label_tier=0) beats higher-priority-source alias match (label_tier=1).
    reg.record(
        'potato_composition_processing',
        'potato starch',
        {'iri': POTATO_STARCH_CHEBI_IRI, 'mapping': 'exact', 'denotation': 'concept', 'verified_ancestor_iris': [POTATO_STARCH_CHEBI_IRI, BFO_MATERIAL_ENTITY]},
        catalog=ref,
        document_key='CompPaper',
    )
    # Force an entry whose prefLabel differs ('tuber starch') while 'potato starch' is only in altLabels in foodon (higher priority).
    reg.data['entries'][f'potato_composition_processing|{PLANT_FOOD_IRI}'] = {
        'domain': 'potato_composition_processing',
        'iri': PLANT_FOOD_IRI,
        'source': 'foodon.owl',
        'prefLabel': 'plant food product',
        'altLabels': ['potato starch'],
        'hiddenLabels': [],
        'bfo_buckets': ['any', 'material', 'continuant'],
        'manual_override': False,
    }
    exact_pref = reg.lookup(
        'potato_composition_processing',
        'potato starch',
        required_ancestors=(BFO_MATERIAL_ENTITY,),
        allowed_sources=allowed_ontology_sources('potato_composition_processing'),
        source_priority=domain_ontology_priority('potato_composition_processing'),
    )
    assert exact_pref is not None
    assert exact_pref['iri'] == POTATO_STARCH_CHEBI_IRI


def test_stage1_domain_prompt_includes_core_entity_vs_condition_guidance():
    soil_prompt = build_standalone_domain_prompt('indian_soil_agronomy')
    comp_prompt = build_standalone_domain_prompt('potato_composition_processing')
    health_prompt = build_standalone_domain_prompt('potato_human_health')

    assert 'core scientific noun phrases' in soil_prompt
    assert 'general BFO distinction' in soil_prompt
    assert 'organic mulching' in soil_prompt
    assert 'Kufri Pukhraj' in soil_prompt
    for biased in ('liquid PSB formulation application', 'LPSBF', 'Fe3(PO4)2', 'phosphate-solubilizing bacteria inoculation'):
        assert biased not in soil_prompt
    for hardcoded in ('potato growth', 'root growth'):
        assert hardcoded not in soil_prompt

    assert 'Extract strictly within this soil & crop paper' in soil_prompt
    assert 'Extract strictly within this composition & processing paper' in comp_prompt
    assert 'Extract strictly within this human nutrition & health paper' in health_prompt
    assert 'qualifiers.' not in soil_prompt
