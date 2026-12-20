"""A paginated term browser and auditable mapping review; no graph endpoint needed."""
from __future__ import annotations

from copy import deepcopy
import json
from collections import Counter
from typing import Literal
from pathlib import Path
from threading import RLock

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ConfigDict, field_validator

from backend.ontology.catalog import catalog
from backend.ontology.inventory import open_inventory
from backend.ontology.registry import entity_registry, relation_registry, property_relations, extraction_inventory
from backend.config.pipeline import ONTOLOGY_WORKSPACE_DIRECTORY as DIRECTORY
from backend.config.pipeline import POST_GROUNDING_STAGES_PAUSED, POST_GROUNDING_PAUSED_MESSAGE, stage_status
from backend.ontology.signatures import claim_signature, inventory_signature
from backend.shared.storage import read_jsonl, stable_hash, utc_now
from backend.shared.artifacts import save_rows
from backend.shared.jobs import ACTIVE_STATUSES
from backend.domain.extraction_review import refresh_eligibility, assertion_eligible, review_status, mapping_meaning_warnings, ELIGIBILITY_POLICY
from backend.ontology.inventory_policy import inventory_stale
from backend.ontology.policies import ENTITY_GROUNDING_POLICY, GROUNDING_POLICY
from backend.ontology.property_types import check_property_types
from backend.ontology.usage import direct_property_allowed
from backend.domain.classification import binding_classified, classification_complete, classification_counts, CLASSIFICATION_POLICY
from backend.domain.paper_domains import active_core_ontology_sources
from backend.stages.ontology_grounding.canonical_registry import CanonicalEntityRegistry, normalize_entity_label
from backend.stages.ontology_grounding.claim_deduplication import build_canonical_claims
from backend.stages.ontology_grounding.grouping import flag_consistency, CONSISTENCY_POLICY
from backend.stages.ontology_grounding.source_context import definition_context_stale
from backend.domain.abbreviations import collect_definitions, expand_claim_names

_cache, _cache_lock = {}, RLock()
_reg_cache, _reg_cache_lock = {}, RLock()


def _dedupe_labels(values):
    seen = set()
    out = []
    for val in values:
        text = ' '.join(str(val or '').split()).strip()
        if not text:
            continue
        low = text.casefold()
        if low not in seen:
            seen.add(low)
            out.append(text)
    return out


def _overlay_entity_metadata(entity, reg):
    if reg is None:
        return entity
    data = getattr(reg, 'data', None) or {}
    entries = data.get('entries') or {}
    broader = data.get('broader_entries') or {}
    cards = data.get('entity_cards') or {}
    iri = entity.get('iri')
    label = entity.get('label') or ''
    norm_lbl = normalize_entity_label(label)
    reg_entry = None
    if iri:
        exact_matches = [e for e in entries.values() if e.get('iri') == iri]
        if exact_matches:
            reg_entry = exact_matches[0]
            alt_pool = [s for e in exact_matches for s in (e.get('altLabels') or ())]
            hidden_pool = [s for e in exact_matches for s in (e.get('hiddenLabels') or ())]
        else:
            alt_pool = []
            hidden_pool = []
    else:
        alt_pool = []
        hidden_pool = []

    if reg_entry is None and norm_lbl:
        for b in broader.values():
            if b.get('normalized_mention') == norm_lbl and (not iri or b.get('iri') == iri):
                reg_entry = b
                alt_pool.extend(b.get('altLabels') or ())
                hidden_pool.extend(b.get('hiddenLabels') or ())
                break

    card = entity.get('entity_card') if isinstance(entity.get('entity_card'), dict) else None
    if card is None and iri:
        for e in entries.values():
            if e.get('iri') == iri and isinstance(e.get('entity_card'), dict):
                card = e['entity_card']
                break
    if card is None and isinstance(reg_entry, dict) and isinstance(reg_entry.get('entity_card'), dict):
        card = reg_entry['entity_card']
    if card is None:
        probe_mentions = [label, *(o.get('source_mention') for o in entity.get('occurrences') or ())]
        probe_norms = {normalize_entity_label(m) for m in probe_mentions if m}
        for rec in cards.values():
            if rec.get('normalized_mention') in probe_norms and isinstance(rec.get('card'), dict):
                card = rec['card']
                break

    updated = {**entity}
    if not updated.get('skos_pref_label') and isinstance(reg_entry, dict):
        updated['skos_pref_label'] = reg_entry.get('prefLabel')
    updated['skos_alt_labels'] = _dedupe_labels([*(updated.get('skos_alt_labels') or ()), *alt_pool])
    updated['skos_hidden_labels'] = _dedupe_labels([*(updated.get('skos_hidden_labels') or ()), *hidden_pool])
    if isinstance(card, dict):
        updated['entity_card'] = deepcopy(card)
    return updated


def _overlay_row_bindings(row, expanded_claim, reg):
    if reg is None:
        return row
    data = getattr(reg, 'data', None) or {}
    entries = data.get('entries') or {}
    broader = data.get('broader_entries') or {}
    bindings = row.get('bindings') or {}
    new_bindings = dict(bindings)
    dom = expanded_claim.get('paper_domain')
    changed = False
    for role in ('subject', 'object'):
        binding = bindings.get(role)
        if not isinstance(binding, dict):
            continue
        iri = binding.get('iri')
        mention = expanded_claim.get(role) or ''
        src_mention = expanded_claim.get(role + '_source_mention') or ''
        norm_mention = normalize_entity_label(mention)
        needs_card = not isinstance(binding.get('entity_card'), dict)
        needs_pref = not binding.get('skos_pref_label')
        needs_alts = not binding.get('skos_alt_labels')
        needs_hidden = not binding.get('skos_hidden_labels')
        if not (needs_card or needs_pref or needs_alts or needs_hidden):
            continue
        reg_entry = entries.get(f"{dom or 'default'}|{iri}") if iri else None
        if reg_entry is None and iri:
            reg_entry = next((e for e in entries.values() if e.get('iri') == iri and e.get('entity_card')), None) or next(
                (e for e in entries.values() if e.get('iri') == iri), None
            )
        if reg_entry is None and norm_mention:
            reg_entry = next(
                (b for b in broader.values() if b.get('normalized_mention') == norm_mention and b.get('domain') == dom and (not iri or b.get('iri') == iri)),
                None,
            ) or next(
                (b for b in broader.values() if b.get('normalized_mention') == norm_mention and (not iri or b.get('iri') == iri)),
                None,
            )
        card = binding.get('entity_card') if isinstance(binding.get('entity_card'), dict) else None
        if card is None:
            for probe in (mention, src_mention):
                if probe:
                    card = reg.get_entity_card(dom, probe)
                    if isinstance(card, dict):
                        break
        if card is None and isinstance(reg_entry, dict) and isinstance(reg_entry.get('entity_card'), dict):
            card = reg_entry['entity_card']
        patched = {**binding}
        if isinstance(reg_entry, dict):
            if needs_pref and reg_entry.get('prefLabel'):
                patched['skos_pref_label'] = reg_entry['prefLabel']
            if needs_alts and reg_entry.get('altLabels'):
                patched['skos_alt_labels'] = list(reg_entry['altLabels'])
            if needs_hidden and reg_entry.get('hiddenLabels'):
                patched['skos_hidden_labels'] = list(reg_entry['hiddenLabels'])
        if iri and binding.get('mapping') in {'exact', 'broader'}:
            if not patched.get('skos_pref_label') and binding.get('label'):
                patched['skos_pref_label'] = binding['label']
            if not patched.get('skos_alt_labels'):
                syns = (binding.get('retrieved_term') or {}).get('exact_synonyms') or ()
                if syns:
                    patched['skos_alt_labels'] = _dedupe_labels(syns)
            if not patched.get('skos_hidden_labels'):
                surfaces = _dedupe_labels([mention, src_mention])
                if surfaces:
                    patched['skos_hidden_labels'] = surfaces
        if isinstance(card, dict) and not isinstance(patched.get('entity_card'), dict):
            patched['entity_card'] = deepcopy(card)
        if patched != binding:
            new_bindings[role] = patched
            changed = True
    if not changed:
        return row
    return {**row, 'bindings': new_bindings}


def saved(path, default):
    if not path.exists():
        return default
    stat = path.stat()
    stamp = stat.st_mtime_ns, stat.st_size
    with _cache_lock:
        if str(path) not in _cache or _cache[str(path)][0] != stamp:
            _cache[str(path)] = stamp, json.loads(path.read_text(encoding='utf-8'))
        return _cache[str(path)][1]


def _format_claim(claim):
    s = claim.get('subject', '')
    sc = claim.get('subject_context') or ''
    r = claim.get('relation', '')
    o = claim.get('object', '')
    oc = claim.get('object_context') or ''
    s_lbl = f"{s} ({sc})" if sc else s
    o_lbl = f"{o} ({oc})" if oc else o
    formatted = claim.get('claim_text') or (f"{s_lbl} → {r} → {o_lbl}" if (s and r and o) else '')
    return s, sc, r, o, oc, formatted


def revision(row):
    return stable_hash(json.dumps(row, sort_keys=True, ensure_ascii=False), 64)


class MappingReview(BaseModel):
    model_config = ConfigDict(extra='forbid')
    role: Literal['subject', 'object', 'relation', 'scope', 'extraction']
    extraction_status: Literal['accepted', 'rejected'] | None = None
    iri: str | None = Field(default=None, max_length=1000)
    mapping: Literal['exact', 'broader', 'narrower', 'related', 'unresolved'] = 'exact'
    denotation: Literal['concept', 'particular', 'state'] = 'concept'
    scope: Literal['in_scope', 'out_of_scope', 'needs_review'] | None = None
    note: str = Field(min_length=3, max_length=2000)
    expected_revision: str = Field(min_length=64, max_length=64)

    @field_validator('note')
    @classmethod
    def meaningful_note(cls, value):
        value = value.strip()
        if len(value) < 3:
            raise ValueError('Provide a review note of at least three non-whitespace characters')
        return value


def searchable_inventory():
    try:
        return open_inventory()
    except (RuntimeError, FileNotFoundError, ValueError):
        return None


def create_router(workspace, *, read_only=False, snapshot_loader=None):
    router = APIRouter(prefix='/api/ontology')
    snap_cache_lock = RLock()
    snap_cache = {'key': None, 'value': None}
    derived_cache = {'key': None, 'value': None}

    def _load_canonical_registry():
        reg_path = workspace.ONTOLOGY_DIR / DIRECTORY / 'entity_registry.json'
        if not reg_path.is_file():
            return None
        stat = reg_path.stat()
        stamp = stat.st_mtime_ns, stat.st_size
        key = str(reg_path)
        with _reg_cache_lock:
            cached = _reg_cache.get(key)
            if not cached or cached[0] != stamp:
                _reg_cache[key] = (stamp, CanonicalEntityRegistry.load(reg_path))
            return _reg_cache[key][1]

    def read_saved(path, default):
        return snapshot_loader(path, default) if snapshot_loader else saved(path, default)
    def reference():
        try:
            return catalog()
        except (OSError, ValueError) as exc:
            raise HTTPException(503, f'Ontology reference unavailable: {exc}') from exc
    def snapshot(ref=None):
        ref = ref if ref is not None else reference()
        snap_path = workspace.ONTOLOGY_DIR / DIRECTORY / 'snapshot.json'
        cache_key = None
        inv_sig = None
        if snapshot_loader is None:
            if snap_path.exists():
                st = snap_path.stat()
                snap_stamp = (st.st_mtime_ns, st.st_size)
            else:
                snap_stamp = None
            inv_sig = None if read_only else inventory_signature(workspace.ONTOLOGY_DIR)
            cache_key = (snap_stamp, ref.signature, ref.rules_signature, inv_sig)
            with snap_cache_lock:
                if snap_cache['key'] == cache_key and snap_cache['value'] is not None:
                    return snap_cache['value']
        elif not read_only:
            inv_sig = inventory_signature(workspace.ONTOLOGY_DIR)
        data = read_saved(snap_path, {})
        if not data:
            result = {'assertions': [], 'entities': [], 'counts': {**classification_counts([], ref), 'mapped_claims': 0}, 'stale': False}
            if snapshot_loader is None:
                with snap_cache_lock:
                    snap_cache['key'] = cache_key
                    snap_cache['value'] = result
            return result
        rows = []
        for row in data.get('assertions', []):
            updated = deepcopy(row)
            if (updated.get('bindings') and all(r in updated['bindings'] for r in ('subject', 'object'))
                    and all('occurrence_id' in updated['bindings'][r] for r in ('subject', 'object'))
                    and 'original_claim' in updated):
                refresh_eligibility(updated, ref)
            else:
                updated.update(
                    extraction_review_status=review_status(updated),
                    property_type_check=check_property_types(updated, ref),
                    mapping_review_warnings=mapping_meaning_warnings(updated, ref),
                    assembly_eligible=assertion_eligible(updated, ref),
                )
            rows.append(updated)
        entities_list = data.get('entities', [])
        if ('entities' in data and rows
                and all(r.get('scope') and r.get('bindings') and all(k in r['bindings'] for k in ('subject', 'object')) for r in rows)
                and all('occurrence_id' in r['bindings'][k] for r in rows for k in ('subject', 'object'))):
            entities_list = entity_registry(rows)
        policy_stale = any(inventory_stale(row) or row.get('policy') not in {GROUNDING_POLICY, ENTITY_GROUNDING_POLICY}
                           or definition_context_stale(row)
                           or row.get('eligibility_policy') != ELIGIBILITY_POLICY
                           or row.get('consistency_policy') != CONSISTENCY_POLICY
                           or row.get('classification_policy') != CLASSIFICATION_POLICY for row in rows)
        data = {**data, 'assertions': rows, 'entities': entities_list, 'counts': {
            **data.get('counts', {}), **classification_counts(rows, ref),
            'mapped_claims': sum(r['assembly_eligible'] for r in rows)}}
        if (data.get('catalog_signature') != ref.signature
                or data.get('rules_signature') != ref.rules_signature
                or policy_stale
                or not read_only and data.get('source_inventory') != inv_sig):
            result = {**data, 'stale': True}
        else:
            result = data
        if snapshot_loader is None:
            with snap_cache_lock:
                snap_cache['key'] = cache_key
                snap_cache['value'] = result
        return result

    def _derived_views(state, ref, reg):
        dkey = None
        if snapshot_loader is None:
            reg_path = workspace.ONTOLOGY_DIR / DIRECTORY / 'entity_registry.json'
            if reg is None:
                reg_stamp = None
            elif reg_path.is_file():
                st = reg_path.stat()
                reg_stamp = (st.st_mtime_ns, st.st_size)
            else:
                reg_stamp = id(reg)
            with snap_cache_lock:
                dkey = (snap_cache['key'], reg_stamp)
                if derived_cache['key'] == dkey and derived_cache['value'] is not None:
                    return derived_cache['value']
        raw_assertions = state.get('assertions', [])
        glossary = collect_definitions([r['original_claim'] for r in raw_assertions])
        expanded_by_id = {}
        enriched_by_id = {}
        for r in raw_assertions:
            cid_key = (r['document_key'], r['candidate_id'])
            expanded = expand_claim_names(r['original_claim'], glossary)
            expanded_by_id[cid_key] = expanded
            enriched_row = _overlay_row_bindings(r, expanded, reg)
            enriched_by_id[cid_key] = {
                **enriched_row,
                'original_claim': expanded,
                'classification_complete': classification_complete(r, ref),
                'revision': revision(r),
            }
        derived = {
            'glossary': glossary,
            'expanded_by_id': expanded_by_id,
            'enriched_by_id': enriched_by_id,
            'canonical_by_scope': {},
            'counts_by_scope': {},
            'entity_lists': {},
        }
        if snapshot_loader is None:
            with snap_cache_lock:
                derived_cache['key'] = dkey
                derived_cache['value'] = derived
        return derived

    def display_fact(fact, ref):
        names = {'http://www.w3.org/2000/01/rdf-schema#subClassOf': 'is a subclass of',
                 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type': 'is an instance of',
                 'http://www.w3.org/2000/01/rdf-schema#subPropertyOf': 'is a subproperty of'}
        return {**fact, **{key + '_label': ref.terms.get(fact[key], {}).get('label') or names.get(fact[key]) or fact[key].rsplit('/', 1)[-1]
                         for key in ('subject', 'predicate', 'object')}}

    @router.get('/status')
    def status():
        ref = reference()
        state = snapshot(ref)
        inv = searchable_inventory()
        core_sources = active_core_ontology_sources()
        class_count = inv.class_count(allowed_sources=core_sources) if inv is not None else ref.selectable_counts['class']
        term_counts = {**ref.selectable_counts, 'class': class_count}
        all_term_counts = {**ref.all_counts, 'class': class_count if inv is not None else ref.all_counts['class']}
        return {'profile': ref.profile, 'catalog_signature': ref.signature, 'reference_terms': len(ref.terms),
                'term_counts': term_counts, 'all_term_counts': all_term_counts,
                'searchable_classes': class_count if inv is not None else None,
                'class_source': 'searchable_inventory' if inv is not None else 'reference_catalog',
                'counts': state.get('counts', {}), 'stale': state.get('stale', False),
                'coverage': ref.manifest['coverage'], 'scientific_validation': 'paused',
                'reasoning': {} if POST_GROUNDING_STAGES_PAUSED else state.get('reasoning_counts', {}),
                'stage_status': stage_status(), 'completed_at': state.get('completed_at')}

    featured_cache = {'key': None, 'terms': []}

    def _featured_snapshot_classes(inv, allowed_sources):
        state = snapshot()
        assertions = state.get('assertions') or []
        cache_key = (state.get('completed_at'), len(assertions), id(inv), allowed_sources)
        if featured_cache['key'] == cache_key:
            return featured_cache['terms']
        counts = Counter()
        for row in assertions:
            if row.get('scope') != 'in_scope':
                continue
            bindings = row.get('bindings') or {}
            for role in ('subject', 'object'):
                binding = bindings.get(role) or {}
                iri = binding.get('iri')
                if iri and binding.get('mapping') in ('exact', 'broader'):
                    counts[iri] += 1
        items = []
        for iri, _cnt in counts.most_common():
            found_term = inv.get_term(iri)
            if found_term and found_term.get('definition') and set(found_term.get('sources') or ()) & allowed_sources:
                items.append((counts[iri], found_term))
        items.sort(key=lambda pair: (-pair[0], pair[1]['label'].casefold(), pair[1]['iri']))
        featured = [t for _, t in items]
        featured_cache['key'] = cache_key
        featured_cache['terms'] = featured
        return featured

    @router.get('/terms')
    def terms(q: str = '', kind: Literal['class', 'object_property', 'data_property'] = 'class',
              selectable: bool = False, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        if kind == 'class' and (inv := searchable_inventory()) is not None:
            core_sources = active_core_ontology_sources()
            if not q.strip():
                featured = _featured_snapshot_classes(inv, core_sources)
                if featured:
                    total = inv.class_count(allowed_sources=core_sources)
                    if offset < len(featured):
                        head = featured[offset:offset + limit]
                        if len(head) == limit:
                            return {'terms': head, 'total': total, 'offset': offset, 'limit': limit}
                        needed = limit - len(head)
                        seen = {t['iri'] for t in featured}
                        rest = inv.search_classes('', limit=min(100, needed + len(featured)), offset=0, allowed_sources=core_sources)['terms']
                        tail = [t for t in rest if t['iri'] not in seen][:needed]
                        return {'terms': head + tail, 'total': total, 'offset': offset, 'limit': limit}
                    return inv.search_classes('', limit=limit, offset=offset - len(featured), allowed_sources=core_sources)
            return inv.search_classes(q, limit=limit, offset=offset, allowed_sources=core_sources)
        return reference().search(q, kind, limit=limit, offset=offset, selectable=selectable)

    @router.get('/hierarchy')
    def hierarchy(kind: Literal['class', 'object_property', 'data_property'] = 'class', parent: str | None = None,
                  limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0)):
        ref = reference()
        allowed = {i for i, t in ref.terms.items() if t['selectable'] and t['kind'] == kind}
        visible = allowed | {a for i in allowed for a in ref.ancestors(i)}
        visible &= ref.terms.keys()
        rows = [ref.brief(i) for i in visible if i in ref.terms and ref.terms[i]['kind'] == kind
                and (i in ref.children[parent] if parent else not set(ref.terms[i]['parents']) & visible)]
        rows.sort(key=lambda r: (r['label'].casefold(), r['iri']))
        return {'terms': [{**r, 'child_count': len(ref.children[r['iri']] & visible),
                           'has_children': bool(ref.children[r['iri']] & visible)} for r in rows[offset:offset + limit]],
                'total': len(rows), 'offset': offset, 'limit': limit}

    def compute_lineage_paths(iri: str, visited: set[str] | None = None) -> list[list[dict]]:
        ref = reference()
        if visited is None:
            visited = set()
        if iri in visited or iri not in ref.terms:
            return []
        visited.add(iri)
        term_kind = ref.terms[iri].get('kind')
        parents = [p for p in ref.terms[iri].get('parents', []) if p in ref.terms and ref.terms[p].get('kind') == term_kind]
        if not parents:
            return [[ref.brief(iri)]]
        paths = []
        for p in parents:
            sub_paths = compute_lineage_paths(p, visited.copy())
            if not sub_paths:
                paths.append([ref.brief(p), ref.brief(iri)])
            else:
                for sp in sub_paths:
                    paths.append(sp + [ref.brief(iri)])
        return paths

    @router.get('/term')
    def term(iri: str):
        ref = reference()
        inv = searchable_inventory()
        if (iri not in ref.terms or ref.terms[iri].get('kind') == 'class') and inv is not None:
            inv_term = inv.get_term(iri)
            if inv_term is not None:
                canonical = ref.canonical_equivalent(iri) if iri in ref.terms else inv_term['canonical_iri']
                resolved_parents = [
                    inv.get_term(p) or (ref.brief(p) if p in ref.terms else {'iri': p, 'id': inv._curie(p), 'label': inv._curie(p)})
                    for p in inv_term.get('parents', [])
                ]
                children = (
                    [ref.brief(ch) for ch in sorted(ref.children.get(iri, set()),
                                                     key=lambda x: ref.terms.get(x, {}).get('label', '').casefold())
                     if ch in ref.terms and ref.terms[ch].get('kind') == 'class']
                    if iri in ref.terms else []
                )
                return {
                    **inv_term,
                    'canonical_iri': canonical,
                    'parents': resolved_parents,
                    'ancestors': inv.ancestors(ref, iri),
                    'lineage_paths': inv.lineage_paths(iri),
                    'children': children,
                    'child_count': len(children),
                    'has_children': bool(children),
                    'catalog_signature': ref.signature,
                    'inventory_signature': inv.signature,
                    'assertion_count': sum(any(b.get('iri') == iri or b.get('canonical_iri') == canonical
                                               for b in r['bindings'].values()) for r in snapshot(ref).get('assertions', [])),
                }
        if iri not in ref.terms:
            matches = [b['retrieved_term'] for r in snapshot(ref).get('assertions', []) for b in r['bindings'].values()
                       if b.get('iri') == iri and b.get('retrieved_term')]
            if not matches:
                raise HTTPException(404, 'Term not present in the frozen reference or the grounded inventory')
            term = matches[0]
            return {**term, 'parents': [ref.brief(p) if p in ref.terms else {'iri': p, 'label': p} for p in term.get('parents', [])],
                    'id': iri.rsplit('/', 1)[-1], 'origin': term.get('source'), 'children': [], 'ancestors': [],
                    'lineage_paths': [], 'has_children': False, 'child_count': 0, 'assertion_count': len(matches),
                    'catalog_signature': ref.signature, 'canonical_iri': iri, 'selectable': False}
        item = ref.brief(iri)
        children = [ref.brief(ch) for ch in sorted(ref.children.get(iri, set()),
                                                   key=lambda x: ref.terms.get(x, {}).get('label', '').casefold())
                    if ch in ref.terms and ref.terms[ch].get('kind') == item.get('kind')]
        return {**item, 'parents': [ref.brief(p) if p in ref.terms else {'iri': p, 'label': p} for p in item['parents']],
                'ancestors': list(ref.ancestors(iri)),
                'lineage_paths': compute_lineage_paths(iri),
                'children': children,
                'child_count': len(children),
                'has_children': bool(children),
                'catalog_signature': ref.signature,
                'assertion_count': sum(any(b.get('iri') == iri or b.get('canonical_iri') == ref.canonical_equivalent(iri)
                                           for b in r['bindings'].values()) for r in snapshot(ref).get('assertions', []))}

    @router.get('/assertions')
    def assertions(iri: str | None = None, document: str | None = None, q: str = '',
                   scope: Literal['all', 'in_scope', 'out_of_scope', 'needs_review'] = 'all',
                   grouped: bool = False,
                   limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0)):
        ref = reference()
        state = snapshot(ref)
        reg = _load_canonical_registry()
        derived = _derived_views(state, ref, reg)
        enriched_by_id = derived['enriched_by_id']
        canonical = ref.canonical_equivalent(iri) if iri else None
        rows = [r for r in state.get('assertions', []) if (not iri or any(b.get('iri') == iri or b.get('canonical_iri') == canonical for b in r['bindings'].values()))
                and (not document or r['document_key'] == document) and (scope == 'all' or r['scope'] == scope)
                and (not q or q.casefold() in json.dumps(r['original_claim'], ensure_ascii=False).casefold())]
        unprocessed = [p.parent.name for p in workspace.ONTOLOGY_DIR.glob('*/candidates.jsonl')
                       if not (p.parent / 'ontology_grounding.jsonl').exists()]
        use_scope_cache = (snapshot_loader is None and not iri and not document and not q)
        counts = None
        if use_scope_cache:
            with snap_cache_lock:
                counts = derived['counts_by_scope'].get(scope)
        if counts is None:
            counts = classification_counts(rows, ref)
            if use_scope_cache:
                with snap_cache_lock:
                    derived['counts_by_scope'][scope] = counts
        if grouped:
            grouped_payload = None
            if use_scope_cache:
                with snap_cache_lock:
                    grouped_payload = derived['canonical_by_scope'].get(scope)
            if grouped_payload is None:
                enriched_rows = [enriched_by_id[(r['document_key'], r['candidate_id'])] for r in rows]
                grouped_payload = build_canonical_claims(enriched_rows, reference=ref)
                if use_scope_cache:
                    with snap_cache_lock:
                        derived['canonical_by_scope'][scope] = grouped_payload
            claims = grouped_payload['claims']
            return {
                'canonical_claims': claims[offset:offset + limit],
                'assertions': [],
                'grouped': True,
                'canonical_summary': grouped_payload['summary'],
                'total': len(claims),
                'raw_total': len(rows),
                'offset': offset,
                'limit': limit,
                'stale': state.get('stale', False),
                'counts': counts,
                'unprocessed_documents': unprocessed,
            }
        page_rows = [enriched_by_id[(r['document_key'], r['candidate_id'])] for r in rows[offset:offset + limit]]
        return {'assertions': page_rows,
                'total': len(rows), 'offset': offset, 'limit': limit, 'stale': state.get('stale', False),
                'counts': counts,
                'unprocessed_documents': unprocessed}

    @router.get('/extracted-claims')
    def extracted_claims(document: str | None = None, q: str = '',
                         limit: int = Query(15, ge=1, le=100), offset: int = Query(0, ge=0)):
        query_cf = q.strip().casefold()
        docs = []
        rows = []
        for path in sorted(workspace.ONTOLOGY_DIR.glob('*/candidates.jsonl')):
            doc_dir = path.parent
            if (doc_dir / 'ontology_grounding.jsonl').exists():
                continue
            doc_key = doc_dir.name
            docs.append(doc_key)
            if document and doc_key != document:
                continue
            candidates = read_jsonl(path)
            glossary = collect_definitions(candidates)
            summary = saved(doc_dir / 'summary.json', {})
            summary = summary if isinstance(summary, dict) else {}
            for cand in candidates:
                expanded = expand_claim_names(cand, glossary)
                if query_cf and query_cf not in json.dumps(expanded, ensure_ascii=False).casefold():
                    continue
                rows.append({
                    'document_key': doc_key,
                    'candidate_id': expanded.get('candidate_id', ''),
                    'paper_domain': expanded.get('paper_domain') or summary.get('paper_domain'),
                    'paper_domain_label': summary.get('paper_domain_label'),
                    'claim': expanded,
                })
        return {
            'claims': rows[offset:offset + limit],
            'total': len(rows),
            'offset': offset,
            'limit': limit,
            'documents': docs,
        }

    @router.get('/entities')
    def entities(q: str = '', document: str | None = None,
                 status: Literal['all', 'classified', 'grounded', 'vocabulary_gap', 'alignment_review', 'classification', 'review'] = 'all',
                 limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0),
                 unique: bool = False):
        ref = reference()
        state = snapshot(ref)
        reg = _load_canonical_registry()
        derived = _derived_views(state, ref, reg)
        expanded_by_id = derived['expanded_by_id']
        assertions = {(r['document_key'], r['candidate_id']): r for r in state.get('assertions', [])}
        glossary = derived['glossary']
        raw_entities = state.get('entities', [])
        unique_key = bool(unique)
        entity_list = None
        if snapshot_loader is None:
            with snap_cache_lock:
                entity_list = derived['entity_lists'].get(unique_key)
        if entity_list is None:
            if unique_key:
                grouped = {}
                for e in raw_entities:
                    norm_lbl = (e.get('label') or '').strip().casefold()
                    key = (norm_lbl, e.get('iri') or '', e.get('mapping') or '', e.get('status') or '', e.get('alignment_category') or '')
                    if key not in grouped:
                        grouped[key] = {
                            **e,
                            'id': f"uniq-{stable_hash(f'{key[0]}|{key[1]}|{key[2]}', 24)}",
                            'skos_alt_labels': _dedupe_labels(e.get('skos_alt_labels') or ()),
                            'skos_hidden_labels': _dedupe_labels(e.get('skos_hidden_labels') or ()),
                            'occurrences': list(e.get('occurrences', []))
                        }
                    else:
                        grouped[key]['occurrences'].extend(e.get('occurrences', []))
                        grouped[key]['skos_alt_labels'] = _dedupe_labels([
                            *grouped[key].get('skos_alt_labels', ()),
                            *(e.get('skos_alt_labels') or ()),
                        ])
                        grouped[key]['skos_hidden_labels'] = _dedupe_labels([
                            *grouped[key].get('skos_hidden_labels', ()),
                            *(e.get('skos_hidden_labels') or ()),
                        ])
                        if grouped[key].get('entity_card') is None and isinstance(e.get('entity_card'), dict):
                            grouped[key]['entity_card'] = deepcopy(e['entity_card'])
                entity_list = [_overlay_entity_metadata(e, reg) for e in grouped.values()]
            else:
                entity_list = [_overlay_entity_metadata(e, reg) for e in raw_entities]
            if snapshot_loader is None:
                with snap_cache_lock:
                    derived['entity_lists'][unique_key] = entity_list
        found = []
        status_counts = Counter({'grounded': 0, 'classified': 0, 'vocabulary_gap': 0, 'alignment_review': 0, 'classification': 0, 'review': 0, 'all': 0})
        for entity in entity_list:
            occurrences = [o for o in entity['occurrences'] if not document or o['document_key'] == document]
            if not occurrences:
                continue
            search_blob = [
                entity['label'],
                entity['iri'],
                entity.get('skos_pref_label'),
                entity.get('skos_alt_labels') or (),
                entity.get('skos_hidden_labels') or (),
                occurrences,
            ]
            if q and q.casefold() not in json.dumps(search_blob, ensure_ascii=False).casefold():
                continue
            status_counts[entity['status']] += 1
            review_flagged = (entity.get('alignment_category') == 'review'
                              or (entity.get('status') == 'alignment_review' and entity.get('mapping') != 'broader'))
            category = ('review' if review_flagged else
                        'classification' if entity['mapping'] == 'broader' else
                        'review' if entity['mapping'] in {'related', 'narrower'} else entity['status'])
            if category in {'classification', 'review'}:
                status_counts[category] += 1
            status_counts['all'] += 1
            is_classified = not review_flagged and (
                binding_classified(entity, 'subject', ref)
                or any(
                    binding_classified(
                        ((assertions.get((o['document_key'], o['candidate_id'])) or {}).get('bindings') or {}).get(o['role']) or {},
                        'subject',
                        ref,
                    )
                    for o in occurrences
                )
            )
            status_counts['classified'] += int(is_classified)
            if status == 'classified' and not is_classified:
                continue
            if status not in {'all', 'classified'} and (category if status in {'classification', 'review'} else entity['status']) != status:
                continue
            found.append({
                **entity,
                'occurrences': occurrences,
                'occurrence_count': len(occurrences),
                'document_count': len({o['document_key'] for o in occurrences}),
            })
        page = []
        for entity in found[offset:offset + limit]:
            occurrences = []
            for occurrence in entity['occurrences']:
                row = assertions.get((occurrence['document_key'], occurrence['candidate_id']))
                if not row:
                    continue
                claim = expanded_by_id.get((occurrence['document_key'], occurrence['candidate_id'])) or expand_claim_names(row['original_claim'], glossary)
                s, sc, r, o, oc, formatted_claim = _format_claim(claim)
                occurrences.append({
                    **occurrence,
                    'claim_assembly_eligible': assertion_eligible(row),
                    'evidence': claim.get('source_evidence_span'),
                    'display_mention': claim.get(occurrence['role'], occurrence.get('source_mention')),
                    'endpoint_context': claim.get(occurrence['role'] + '_context') or '',
                    'claim_text': formatted_claim,
                    'claim': {
                        'candidate_id': occurrence['candidate_id'],
                        'subject': s,
                        'subject_context': sc,
                        'relation': r,
                        'object': o,
                        'object_context': oc,
                    },
                    'qualifiers': claim.get('qualifiers') or {},
                    'reason': row['bindings'][occurrence['role']]['reason'],
                })
            label = entity['label']
            if entity['status'] != 'grounded' and occurrences:
                label = occurrences[0]['display_mention'] or label
            page.append({**entity, 'label': label, 'occurrences': occurrences})
        return {'entities': page, 'total': len(found), 'offset': offset, 'limit': limit,
                'stale': state.get('stale', False), 'counts': state.get('counts', {}),
                'status_counts': dict(status_counts),
                'canonical_registry_stats': reg.stats() if reg else state.get('canonical_entity_registry')}

    @router.get('/relations')
    def relations(q: str = '', document: str | None = None,
                  group_by: Literal['alignment', 'property'] = 'alignment',
                  scope: Literal['in_scope', 'all'] = 'in_scope',
                  status: Literal['grounded', 'classification', 'classified', 'unresolved', 'unused', 'all'] = 'grounded',
                  limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0)):
        ref = reference()
        state = snapshot(ref)
        reg = _load_canonical_registry()
        derived = _derived_views(state, ref, reg)
        expanded_by_id = derived['expanded_by_id']
        raw_assertions = state.get('assertions', [])
        assertions = {(r['document_key'], r['candidate_id']): r for r in raw_assertions}
        glossary = derived['glossary']
        if group_by == 'property':
            if status == 'unused':
                raise HTTPException(422, 'Unused reference properties are available in the Ontology browser')
            result = property_relations(raw_assertions, ref, scope=scope, document=document, q=q,
                status=status, limit=limit, offset=offset, inventory=extraction_inventory(workspace.ONTOLOGY_DIR))
            for item in result['relations']:
                for occurrence in item['occurrences']:
                    row = assertions[(occurrence['document_key'], occurrence['candidate_id'])]
                    claim = expanded_by_id.get((occurrence['document_key'], occurrence['candidate_id'])) or expand_claim_names(row['original_claim'], glossary)
                    occurrence.update(evidence=claim.get('source_evidence_span'), claim_text=_format_claim(claim)[-1])
            return {**result, 'stale': state.get('stale', False)}
        built = relation_registry(raw_assertions, ref, scope=scope, document=document)
        needle = q.strip().casefold()

        def matches(item):
            if not needle:
                return True
            haystack = [item['label'], item.get('iri'), item.get('term_id'), item.get('definition'),
                        *(v['label'] for v in item.get('raw_variants', []))]
            for occ in item.get('occurrences', []):
                row = assertions.get((occ['document_key'], occ['candidate_id']))
                claim = (expanded_by_id.get((occ['document_key'], occ['candidate_id'])) or expand_claim_names(row['original_claim'], glossary)) if row else {}
                _, _, _, _, _, text = _format_claim(claim)
                haystack.extend([occ.get('relation_phrase'), occ.get('reason'), occ.get('candidate_id'), text])
            return needle in ' '.join(str(x) for x in haystack if x).casefold()

        extracted = [item for item in built['extracted'] if matches(item)]
        unused = [item for item in built['unused'] if matches(item)]
        status_counts = {
            'grounded': sum(1 for item in extracted if item['status'] == 'grounded'),
            'classification': sum(1 for item in extracted if item['status'] == 'classification'),
            'classified': sum(1 for item in extracted if item['status'] in {'grounded', 'classification'}),
            'unresolved': sum(1 for item in extracted if item['status'] == 'unresolved'),
            'unused': len(unused),
            'all': len(extracted),
        }
        pool = (unused if status == 'unused' else extracted if status == 'all' else
                [item for item in extracted if item['status'] in {'grounded', 'classification'}]
                if status == 'classified' else [item for item in extracted if item['status'] == status])
        page = []
        for item in pool[offset:offset + limit]:
            occurrences = []
            for occ in item['occurrences']:
                row = assertions.get((occ['document_key'], occ['candidate_id']))
                if not row:
                    continue
                claim = expanded_by_id.get((occ['document_key'], occ['candidate_id'])) or expand_claim_names(row['original_claim'], glossary)
                _, _, _, _, _, formatted_claim = _format_claim(claim)
                occurrences.append({
                    **occ,
                    'evidence': claim.get('source_evidence_span'),
                    'claim_text': formatted_claim,
                })
            page.append({**item, 'occurrences': occurrences})
        return {
            'relations': page,
            'total': len(pool),
            'offset': offset,
            'limit': limit,
            'stale': state.get('stale', False),
            'summary': built['summary'],
            'status_counts': status_counts,
        }

    @router.get('/reasoning')
    def reasoning(iri: str | None = None, kind: Literal['derived', 'asserted', 'all'] = 'derived',
                  limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0)):
        state = snapshot()
        merged = state.get('merged_chains')
        if merged is None and state.get('assertions'):
            from backend.stages.ontology_reasoning.merging import build_merged_chains
            merged = build_merged_chains(state['assertions'], reference())
        if POST_GROUNDING_STAGES_PAUSED:
            payload = {'status': 'paused', 'message': POST_GROUNDING_PAUSED_MESSAGE, 'facts': [],
                       'total': 0, 'coverage': {'assessed': False}, 'counts': {}, 'issues': [],
                       'offset': offset, 'limit': limit, 'scientific_validation': 'paused'}
            if merged is not None:
                payload['merged_chains'] = merged
            return payload
        data = read_saved(workspace.ONTOLOGY_DIR / DIRECTORY / 'reasoning.json', {})
        facts = [r for r in data.get('facts', []) if (kind == 'all' or r['kind'] == kind)
                 and (not iri or iri in (r['subject'], r['predicate'], r['object']))]
        ref = reference()
        payload = {'facts': [display_fact(f, ref) for f in facts[offset:offset + limit]], 'total': len(facts), 'coverage': data.get('coverage', {}),
                   'counts': data.get('counts', {}), 'issues': data.get('issues', []),
                   'stale': state.get('stale', False), 'offset': offset, 'limit': limit,
                   'biological_rules': ref.profile.get('biological_rules', []),
                   'scientific_validation': 'paused'}
        if merged is not None:
            payload['merged_chains'] = merged
        return payload

    @router.get('/proof')
    def proof(id: str):
        if POST_GROUNDING_STAGES_PAUSED:
            raise HTTPException(409, POST_GROUNDING_PAUSED_MESSAGE)
        data = read_saved(workspace.ONTOLOGY_DIR / DIRECTORY / 'reasoning.json', {})
        facts = {f['id']: f for f in data.get('facts', [])}
        if id not in facts:
            raise HTTPException(404, 'Inference not found')
        found, pending = {}, [id]
        while pending:
            key = pending.pop()
            if key not in found:
                if key not in facts:
                    raise HTTPException(409, 'A premise is missing; rebuild reasoning')
                found[key] = facts[key]
                pending.extend(facts[key]['premises'])
        ref = reference()
        return {'conclusion': display_fact(facts[id], ref), 'proof': [display_fact(f, ref) for f in found.values()], 'scientific_validation': 'paused'}

    @router.get('/export')
    def export():
        if POST_GROUNDING_STAGES_PAUSED:
            raise HTTPException(409, 'RDF export is paused after ontology grounding; historical exports are preserved.')
        path = workspace.ONTOLOGY_DIR / DIRECTORY / 'assertions.ttl'
        if not path.exists():
            raise HTTPException(404, 'Ground saved claims first')
        return FileResponse(path, media_type='text/turtle', filename='ontology_assertions.ttl')

    @router.post('/pdfs/{pdf_id}/claims/{candidate_id}/review')
    def review(pdf_id: str, candidate_id: str, options: MappingReview):
        if read_only:
            raise HTTPException(403, 'Published ontology results are read-only')
        ref = reference()
        with workspace._lock:
            if any(j['status'] in ACTIVE_STATUSES for j in workspace._jobs.values()):
                raise HTTPException(409, 'Stop or finish the active run before changing a mapping')
            path = workspace._output_dir(workspace._pdf_path(pdf_id)) / 'ontology_grounding.jsonl'
            rows = read_jsonl(path)
            row = next((r for r in rows if r['candidate_id'] == candidate_id), None)
            if row is None:
                raise HTTPException(404, 'Ground this claim before reviewing its mapping')
            if options.role == 'relation' and row['bindings']['relation'].get('fixed_from_extraction'):
                raise HTTPException(409, 'The relation is fixed by the saved extraction. Review the endpoint mappings.')
            source = next((c for c in read_jsonl(path.parent / 'candidates.jsonl') if c['candidate_id'] == candidate_id), None)
            if source is None or source.get('schema_error') or claim_signature(source) != row['claim_signature']:
                raise HTTPException(409, 'The extracted claim changed. Reground it before reviewing.')
            if (inventory_stale(row) or definition_context_stale(row)
                    or row.get('policy') not in {GROUNDING_POLICY, ENTITY_GROUNDING_POLICY}
                    or row['catalog_signature'] != ref.signature or revision(row) != options.expected_revision):
                raise HTTPException(409, 'The claim/reference changed. Refresh before reviewing.')
            history = {'at': utc_now(), 'role': options.role, 'note': options.note,
                       'before': row.get('extraction_review') if options.role == 'extraction' else row.get('scope') if options.role == 'scope' else dict(row['bindings'][options.role])}
            if options.role == 'extraction':
                if options.extraction_status is None:
                    raise HTTPException(422, 'Choose accepted or rejected extraction')
                row['extraction_review'] = {'status': options.extraction_status, 'note': options.note,
                    'claim_signature': row['claim_signature'], 'at': utc_now()}
            elif options.role == 'scope':
                if not options.scope:
                    raise HTTPException(422, 'Select a scope decision')
                row['scope'], row['scope_reason'] = options.scope, options.note
            else:
                term = ref.terms.get(options.iri)
                binding = row['bindings'][options.role]
                retrieved = next((t for t in binding.get('candidate_terms', []) if t['iri'] == options.iri), None)
                if retrieved and options.role != 'relation':
                    term = {**retrieved, 'selectable': True, 'deprecated': False}
                if options.role != 'relation' and 'candidate_terms' in binding and options.mapping != 'unresolved' and not retrieved:
                    raise HTTPException(422, 'Select a class supplied for this endpoint')
                if options.role == 'relation' and row.get('inventory_signature') and options.mapping != 'unresolved' and term:
                    from backend.ontology.inventory import open_inventory
                    issue = open_inventory().relation_issue(ref, row['original_claim'], row['bindings'], options.iri, options.mapping)
                    if issue:
                        raise HTTPException(422, issue)
                expected_kind = 'object_property' if options.role == 'relation' else 'class'
                if options.mapping != 'unresolved' and (term is None or not term['selectable'] or term['deprecated'] or term['kind'] != expected_kind):
                    raise HTTPException(422, 'Select a permitted concept/property from the active schema')
                if options.role == 'relation' and options.mapping not in {'exact', 'broader', 'unresolved'}:
                    raise HTTPException(422, 'Relationship mapping must be exact, broader or unresolved')
                if options.role == 'relation' and options.mapping == 'exact' and not direct_property_allowed(options.iri):
                    raise HTTPException(422, 'This upstream grouping property permits broader classification only')
                b = row['bindings'][options.role]
                adjusted = b.pop('consistency_adjustment', None)
                b.update(iri=options.iri if options.mapping != 'unresolved' else None,
                         label=term['label'] if term and options.mapping != 'unresolved' else None,
                         mapping=options.mapping, reason=options.note)
                b['canonical_iri'] = ref.canonical_equivalent(b['iri']) if b['iri'] else None
                if options.role != 'relation':
                    b['denotation'] = options.denotation
                    b.pop('retrieved_term', None)
                    b.pop('components', None)
                    b.pop('verified_ancestor_iris', None)
                    b.pop('admission_reason', None)
                    if retrieved and b['iri']:
                        from backend.ontology.inventory import open_inventory
                        probe = dict(b)
                        methods = ' '.join(context['text'] for context in row.get('source_definition_context', {}).get(options.role, ()))
                        open_inventory().admit(row['original_claim'], options.role, probe, retrieved, methods)
                        if probe['mapping'] != options.mapping:
                            raise HTTPException(422, probe['admission_reason'])
                        b['retrieved_term'] = retrieved
                        b['verified_ancestor_iris'] = open_inventory().ancestors(ref, b['iri'])
                        if 'components' in probe:
                            b['components'] = probe['components']
                    if adjusted and 'concept_key' in b:
                        from backend.evaluation.extract_then_ground import annotate_endpoint_identities
                        annotate_endpoint_identities(row['original_claim'], row['bindings'])
                if row['original_claim'].get('measured_comparison'):
                    from backend.domain.measured_comparison import assess_observation
                    from backend.ontology.inventory import open_inventory
                    assess_observation(row, open_inventory())
            row.setdefault('review_history', []).append(history)
            if options.role != 'extraction':
                row['mapping_review'] = 'manually_reviewed'
            refresh_eligibility(row, ref)
            flag_consistency(rows)
            save_rows(path, rows)
            workspace.rebuild_ontology(workspace.ONTOLOGY_DIR, ref)
            with snap_cache_lock:
                snap_cache['key'] = None
                snap_cache['value'] = None
                derived_cache['key'] = None
                derived_cache['value'] = None
                featured_cache['key'] = None
            label = 'Extraction review' if options.role == 'extraction' else 'Mapping'
            return {'message': label + ' saved. This is not scientific validation.', 'revision': revision(row)}
    return router
