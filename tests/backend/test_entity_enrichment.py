"""Unit and integration tests for Guide's Stage 2 Entity Card enrichment ([[Generated], [Extracted]])."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backend.domain.paper_domains import allowed_ontology_sources, domain_ontology_priority
from backend.ontology.catalog import catalog as load_catalog
from backend.ontology.inventory import open_inventory
from backend.providers.structured_output import SchemaValidationError
from backend.stages.ontology_grounding.canonical_registry import CanonicalEntityRegistry
from backend.stages.ontology_grounding.entity_enrichment import (
    ENTITY_CARD_SCHEMA,
    enrichment_search_queries,
    validate_and_normalize_entity_card,
)
from backend.stages.ontology_grounding.grounder import ground_claims
from tests.backend.test_canonical_entity_registry import (
    DIETARY_FIBER_IRI,
    DIETARY_PHOSPHORUS_IRI,
    POTATO_IRI,
    _entity_claim,
    _make_catalog,
)


def test_entity_card_validation_enforces_generated_vs_extracted_pair_rule():
    # Reject flat lists instead of [[Generated], [Extracted]] pairs.
    bad = {
        'canonical_name': 'potato',
        'entity_kind': 'food',
        'category': ['tuber'],
        'description': [['Edible tuber.'], []],
        'alt_names': [['aloo'], []],
        'scientific_name': [['Solanum tuberosum'], []],
        'varieties': [[], []],
    }
    with pytest.raises(SchemaValidationError):
        validate_and_normalize_entity_card(bad)

    # Deduplicate generated items already stated in extracted text, and keep scientific capitalization.
    raw = {
        'canonical_name': '  Potato  ',
        'entity_kind': 'food',
        'category': [['Tuber', 'Root Vegetable'], ['tuber']],
        'description': [['Starchy subterranean tuber.'], []],
        'alt_names': [['Aloo', 'batata', 'spud'], ['Batata']],
        'scientific_name': [['Solanum tuberosum'], []],
        'varieties': [['Kufri Pukhraj'], ['Badami aloo']],
    }
    norm = validate_and_normalize_entity_card(raw)
    assert norm['canonical_name'] == 'potato'
    assert norm['category'] == [['root vegetable'], ['tuber']]
    assert norm['alt_names'] == [['aloo', 'spud'], ['batata']]
    assert norm['scientific_name'] == [['Solanum tuberosum'], []]
    assert norm['varieties'] == [['Kufri Pukhraj'], ['Badami aloo']]

    queries = enrichment_search_queries(norm, 'batata')
    assert 'potato' in queries
    assert 'Solanum tuberosum' in queries
    assert 'aloo' in queries
    assert 'batata' not in [q.casefold() for q in queries]


def test_inventory_exact_match_and_enrichment_retrieval(monkeypatch):
    monkeypatch.setenv('HF_HUB_OFFLINE', '1')
    ref = load_catalog()
    inv = open_inventory()
    if inv.semantic_index() is None:
        pytest.skip('Local semantic index absent in this test environment')

    comp_sources = allowed_ontology_sources('potato_composition_processing')
    assert inv.has_exact_label_match('potato', allowed_sources=comp_sources) is True
    assert inv.has_exact_label_match('potatoes', allowed_sources=comp_sources) is True
    assert inv.has_exact_label_match('potato starch', allowed_sources=comp_sources) is True
    assert inv.has_exact_label_match('amylose', allowed_sources=comp_sources) is True

    assert inv.has_exact_label_match('batata', allowed_sources=comp_sources) is False
    assert inv.has_exact_label_match('Badami aloo', allowed_sources=comp_sources) is False
    assert inv.has_exact_label_match('potato glycoalkaloids', allowed_sources=comp_sources) is False

    # Without enrichment queries, regional Indian name 'batata' fails to retrieve FOODON_03315354 (potato).
    without_enrich = inv.candidates(
        ref,
        'batata',
        'food',
        'Boiled batata contains dietary phosphorus.',
        (),
        allowed_sources=comp_sources,
        source_priority=domain_ontology_priority('potato_composition_processing'),
    )
    assert all(h['iri'] != POTATO_IRI for h in without_enrich)

    # With Guide Stage 2 enrichment queries, FOODON_03315354 surfaces cleanly at rank #1.
    with_enrich = inv.candidates(
        ref,
        'batata',
        'food',
        'Boiled batata contains dietary phosphorus.',
        (),
        allowed_sources=comp_sources,
        source_priority=domain_ontology_priority('potato_composition_processing'),
        enrichment_queries=['potato', 'Solanum tuberosum', 'aloo'],
    )
    assert with_enrich
    assert with_enrich[0]['iri'] == POTATO_IRI


class _EnrichAndGroundClient:
    model = 'offline-enrichment-grounder'

    def __init__(self):
        self.enrichment_calls = []
        self.grounding_calls = []
        self.settings = SimpleNamespace(
            task_thinking={'pathway_assembly': False},
            pathway_assembly_input_characters=140000,
            ontology_grounding_output_format='json',
        )

    def chat_json(self, system, user, **kwargs):
        data = json.loads(user)
        if kwargs.get('json_schema') == ENTITY_CARD_SCHEMA or 'entity_mention' in data:
            mention = data['entity_mention']
            self.enrichment_calls.append(mention)
            if mention.casefold() in {'batata', 'aaloo', 'aloo'}:
                ans = {
                    'canonical_name': 'potato',
                    'entity_kind': 'food',
                    'category': [['root vegetable', 'food'], []],
                    'description': [['Starchy edible tuber of Solanum tuberosum.'], []],
                    'alt_names': [['aloo', 'aaloo', 'batata'], []],
                    'scientific_name': [['Solanum tuberosum'], []],
                    'varieties': [[], []],
                }
            else:
                ans = {
                    'canonical_name': mention.casefold(),
                    'entity_kind': 'nutrient_or_chemical',
                    'category': [['nutrient'], []],
                    'description': [[f'Dietary component: {mention}.'], []],
                    'alt_names': [[], []],
                    'scientific_name': [[], []],
                    'varieties': [[], []],
                }
            kwargs['response_check'](ans)
            return ans

        self.grounding_calls.append(data)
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
                card = claim.get(role + '_entity_card') or {}
                lookup_names = {mention}
                if card.get('canonical_name'):
                    lookup_names.add(card['canonical_name'].casefold())
                choice = next(
                    (a for a in candidates if data['terms'][a]['label'].casefold() in lookup_names),
                    None,
                )
                row[role] = {
                    'term': choice,
                    'mapping': 'exact' if choice else 'unresolved',
                    'reason': 'Matched canonical entity via enrichment card and ontology definition.',
                }
            answer['results'].append(row)
        kwargs['response_check'](answer)
        return answer


def test_guide_stage2_enrichment_resolves_indian_food_names_without_hardcoding(tmp_path, monkeypatch):
    ref = _make_catalog()
    reg_path = tmp_path / 'entity_registry.json'
    paper1 = tmp_path / 'paper1'
    paper1.mkdir()

    # Paper 1 mentions regional name 'batata' -> triggers Stage 2 Entity Card once, grounds to potato (FOODON:03315354).
    claims_p1 = [
        _entity_claim('c1', subject='batata', obj='dietary phosphorus', doc='paper1'),
    ]
    client1 = _EnrichAndGroundClient()
    rows1 = ground_claims(
        claims_p1,
        paper1,
        ref,
        client1,
        batch_size=1,
        canonical_registry_path=reg_path,
        enrich_entities=True,
    )
    assert rows1[0]['bindings']['subject']['iri'] == POTATO_IRI
    assert rows1[0]['bindings']['object']['iri'] == DIETARY_PHOSPHORUS_IRI
    assert 'batata' in client1.enrichment_calls
    assert 'dietary phosphorus' in client1.enrichment_calls  # no inventory passed -> both unknown entities enriched once

    # Inspect saved registry: SKOS altLabels now include 'aaloo', 'aloo', 'batata', 'Solanum tuberosum' + full entity_card!
    reg = CanonicalEntityRegistry.load(reg_path)
    potato_entry = reg.data['entries'][f'potato_composition_processing|{POTATO_IRI}']
    alt_lows = {s.casefold() for s in potato_entry['altLabels']}
    assert {'aaloo', 'aloo', 'batata', 'solanum tuberosum'} <= alt_lows
    assert potato_entry['entity_card']['canonical_name'] == 'potato'
    assert potato_entry['entity_card']['scientific_name'] == [['Solanum tuberosum'], []]

    # Seed dietary fiber once so Paper 2 tests full zero-LLM reuse of 'aaloo' via the enriched SKOS card!
    paper1b = tmp_path / 'paper1b'
    paper1b.mkdir()
    ground_claims(
        [_entity_claim('c1b', subject='potato', obj='dietary fiber', doc='paper1b')],
        paper1b, ref, _EnrichAndGroundClient(), batch_size=1, canonical_registry_path=reg_path, enrich_entities=True,
    )

    paper2 = tmp_path / 'paper2'
    paper2.mkdir()
    client2 = _EnrichAndGroundClient()
    rows2 = ground_claims(
        [_entity_claim('c2', subject='aaloo', subject_mention='Aaloo', obj='dietary fiber', doc='paper2')],
        paper2,
        ref,
        client2,
        batch_size=1,
        canonical_registry_path=reg_path,
        enrich_entities=True,
    )
    # Zero enrichment calls and zero grounding calls — resolved straight through enriched SKOS registry!
    assert client2.enrichment_calls == []
    assert client2.grounding_calls == []
    assert rows2[0]['bindings']['subject']['iri'] == POTATO_IRI
    assert rows2[0]['bindings']['object']['iri'] == DIETARY_FIBER_IRI
    assert rows2[0].get('canonical_registry_reuse') is True

    # Verify backend API exposes SKOS labels, Stage 2 Entity Card, and alias search cleanly.
    from threading import RLock
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from backend.pipelines.ontology import rebuild
    from backend.shared.artifacts import save_rows
    from backend.shared.ontology_browser import create_router

    # rebuild() reads ONTOLOGY_DIR/*/candidates.jsonl + ontology_grounding.jsonl + .ontology_grounding/entity_registry.json
    import shutil
    grounding_dir = tmp_path / '.ontology_grounding'
    grounding_dir.mkdir(exist_ok=True)
    shutil.copy2(reg_path, grounding_dir / 'entity_registry.json')
    save_rows(paper1 / 'candidates.jsonl', claims_p1)
    save_rows(paper2 / 'candidates.jsonl', [_entity_claim('c2', subject='aaloo', subject_mention='Aaloo', obj='dietary fiber', doc='paper2')])
    rebuild(tmp_path, ref)
    monkeypatch.setattr('backend.shared.ontology_browser.catalog', lambda: ref)

    workspace = SimpleNamespace(
        ONTOLOGY_DIR=tmp_path,
        _lock=RLock(),
        _jobs={},
        _pdf_path=lambda _id: tmp_path / 'paper.pdf',
        _output_dir=lambda _id: paper1,
        rebuild_ontology=rebuild,
    )
    app = FastAPI()
    app.include_router(create_router(workspace))
    with TestClient(app) as client:
        ent_resp = client.get('/api/ontology/entities', params={'unique': 'true', 'q': 'batata', 'status': 'classified'}).json()
        assert ent_resp['canonical_registry_stats']['exact_entities'] >= 3
        potato_items = [e for e in ent_resp['entities'] if e.get('iri') == POTATO_IRI]
        assert len(potato_items) == 1
        potato_ui = potato_items[0]
        assert potato_ui['document_count'] == 2
        assert 'batata' in [s.casefold() for s in potato_ui['skos_alt_labels']]
        assert potato_ui['entity_card']['canonical_name'] == 'potato'

        ass_resp = client.get('/api/ontology/assertions', params={'scope': 'in_scope'}).json()
        p2_row = next(r for r in ass_resp['assertions'] if r['candidate_id'] == 'c2')
        assert p2_row['bindings']['subject']['entity_card']['canonical_name'] == 'potato'


def test_stage2_enrichment_runs_for_all_entities_even_with_exact_local_match(tmp_path):
    """Exact-label entities still receive Stage 2 Entity Cards when enrich_entities=True."""
    ref = _make_catalog()
    reg_path = tmp_path / 'entity_registry.json'
    paper_dir = tmp_path / 'paper_exact'
    paper_dir.mkdir()

    class _ExactInventoryStub:
        signature = 'test-inv-exact'

        def has_exact_label_match(self, phrase, *, allowed_sources=None):
            return True  # Would previously have skipped every entity!

        def candidates(self, catalog, mention, kind, evidence, refs, **kwargs):
            low = mention.casefold()
            terms = [t for t in catalog.terms.values() if t.get('kind') == 'class']
            matched = [t for t in terms if t['label'].casefold() == low] or terms[:3]
            return [
                {
                    'iri': t['iri'],
                    'id': t['id'],
                    'label': t['label'],
                    'source': t['source'],
                    'exact_synonyms': t.get('exact_synonyms', []),
                    'definition': t.get('definition', ''),
                }
                for t in matched[:5]
            ]

        def admit(self, claim, role, binding, concept, methods):
            return binding

        def lineage(self, catalog, iri):
            return sorted(catalog.ancestors(iri) | {iri})

        def ancestors(self, catalog, iri):
            return sorted(catalog.ancestors(iri) | {iri})

        def definitions(self, catalog, iris):
            return {i: '' for i in iris}

        def get_term(self, iri):
            return ref.terms.get(iri)

        def relation_issue(self, *args, **kwargs):
            return None

    inv = _ExactInventoryStub()
    client = _EnrichAndGroundClient()
    rows = ground_claims(
        [
            _entity_claim('e1', subject='potato', obj='dietary phosphorus', doc='paper_exact'),
            _entity_claim('e2', subject='potato', obj='dietary fiber', doc='paper_exact'),
        ],
        paper_dir,
        ref,
        client,
        inventory=inv,
        batch_size=1,
        canonical_registry_path=reg_path,
        enrich_entities=True,
    )
    # Every unique entity received an Entity Card even though has_exact_label_match returned True!
    assert {'potato', 'dietary phosphorus', 'dietary fiber'} <= {c.casefold() for c in client.enrichment_calls}
    assert client.enrichment_calls.count('potato') == 1  # deduplicated across e1 and e2
    assert all(r['bindings']['subject']['entity_card']['canonical_name'] == 'potato' for r in rows)
    reg = CanonicalEntityRegistry.load(reg_path)
    assert reg.get_entity_card('potato_composition_processing', 'potato')['canonical_name'] == 'potato'
    assert reg.get_entity_card('potato_composition_processing', 'dietary phosphorus')['canonical_name'] == 'dietary phosphorus'
    assert reg.get_entity_card('potato_composition_processing', 'dietary fiber')['canonical_name'] == 'dietary fiber'


def test_complete_trait_components_record_skos_and_reused_entries_backfill_cards(tmp_path):
    """Complete TO trait components record SKOS labels, while partial composites skip; reused entries missing cards backfill both."""
    from backend.stages.ontology_grounding.canonical_registry import has_incomplete_components

    ref = _make_catalog()
    to_iri = 'http://purl.obolibrary.org/obo/TO_0003067'
    ref.terms[to_iri] = {
        'iri': to_iri,
        'id': 'TO:0003067',
        'label': 'subterranean shoot axis tuber nitrogen content',
        'kind': 'class',
        'source': 'to.owl',
        'exact_synonyms': ['tuber nitrogen content (exact)'],
        'parents': ['http://purl.obolibrary.org/obo/PATO_0000001'],
        'deprecated': False,
        'selectable': True,
        'origin': 'established_ontology',
    }
    complete_binding = {
        'iri': to_iri,
        'mapping': 'exact',
        'denotation': 'concept',
        'verified_ancestor_iris': [to_iri, 'http://purl.obolibrary.org/obo/PATO_0000001'],
        'components': {'status': 'named_exact', 'grounding_completeness': 'complete'},
    }
    partial_binding = {
        'iri': to_iri,
        'mapping': 'broader',
        'denotation': 'concept',
        'components': {'status': 'partial', 'grounding_completeness': 'partial'},
    }
    assert has_incomplete_components(complete_binding) is False
    assert has_incomplete_components(partial_binding) is True

    reg_path = tmp_path / 'entity_registry.json'
    reg = CanonicalEntityRegistry.load(reg_path)
    recorded = reg.record(
        'indian_soil_agronomy',
        'potato tuber nitrogen content',
        complete_binding,
        catalog=ref,
        document_key='Bansal_2025',
    )
    assert recorded is not None
    assert recorded['prefLabel'] == 'subterranean shoot axis tuber nitrogen content'
    assert 'tuber nitrogen content' in recorded['altLabels']
    assert 'potato tuber nitrogen content' in recorded['hiddenLabels']
    assert reg.record('indian_soil_agronomy', 'partial trait', partial_binding, catalog=ref) is None

    # Pre-seed registry with an older exact entry WITHOUT entity_card, then run ground_claims -> reused claims must backfill cards AND SKOS!
    reg.record(
        'potato_composition_processing',
        'potato',
        {'iri': POTATO_IRI, 'mapping': 'exact', 'denotation': 'concept', 'verified_ancestor_iris': [POTATO_IRI]},
        catalog=ref,
        document_key='OldPaper',
    )
    reg.record(
        'potato_composition_processing',
        'dietary fiber',
        {'iri': DIETARY_FIBER_IRI, 'mapping': 'exact', 'denotation': 'concept', 'verified_ancestor_iris': [DIETARY_FIBER_IRI]},
        catalog=ref,
        document_key='OldPaper',
    )
    reg.save()

    out_dir = tmp_path / 'paper_reused_backfill'
    out_dir.mkdir()
    client = _EnrichAndGroundClient()
    rows = ground_claims(
        [_entity_claim('r1', subject='potato', obj='dietary fiber', doc='paper_reused_backfill')],
        out_dir,
        ref,
        client,
        batch_size=1,
        canonical_registry_path=reg_path,
        enrich_entities=True,
    )
    assert rows[0].get('canonical_registry_reuse') is True
    assert client.grounding_calls == []
    assert {'potato', 'dietary fiber'} <= {c.casefold() for c in client.enrichment_calls}
    for role in ('subject', 'object'):
        b = rows[0]['bindings'][role]
        assert b.get('skos_pref_label')
        assert b.get('skos_hidden_labels')
        assert isinstance(b.get('entity_card'), dict)


def test_entity_enrichment_retries_empty_generated_and_strips_non_taxon_scientific_name():
    from backend.stages.ontology_grounding.entity_enrichment import enrich_entity, has_generated_knowledge

    # Non-food / non-chemical kinds must not keep species binomial names in scientific_name.
    trait_card = validate_and_normalize_entity_card({
        'canonical_name': 'potato tuber yield',
        'entity_kind': 'crop_or_soil_trait',
        'category': [['agronomic trait'], []],
        'description': [['Harvestable tuber mass per unit area.'], []],
        'alt_names': [['tuber yield'], []],
        'scientific_name': [['Solanum tuberosum'], []],
        'varieties': [[], []],
    })
    assert trait_card['scientific_name'] == [[], []]

    class _RetryOnceClient:
        def __init__(self):
            self.calls = 0

        def chat_json(self, system, user, **kwargs):
            self.calls += 1
            if self.calls == 1:
                ans = {
                    'canonical_name': 'magnesium',
                    'entity_kind': 'nutrient_or_chemical',
                    'category': [[], ['essential mineral']],
                    'description': [[], ['mineral reported in potatoes']],
                    'alt_names': [[], ['mg']],
                    'scientific_name': [[], ['magnesium']],
                    'varieties': [[], []],
                }
            else:
                assert 'retry_note' in json.loads(user)
                ans = {
                    'canonical_name': 'magnesium',
                    'entity_kind': 'nutrient_or_chemical',
                    'category': [['essential mineral'], []],
                    'description': [['an essential dietary mineral required for enzyme activity.'], ['mineral reported in potatoes']],
                    'alt_names': [[], ['mg']],
                    'scientific_name': [['Magnesium'], []],
                    'varieties': [[], []],
                }
            kwargs['response_check'](ans)
            return ans

    client = _RetryOnceClient()
    card = enrich_entity(client, 'magnesium', ['Potatoes provide 48 mg of magnesium.'], domain='potato_human_health')
    assert client.calls == 2
    assert has_generated_knowledge(card) is True
    assert card['category'][0] == ['essential mineral']
