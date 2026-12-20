"""Persistent SKOS canonical entity registry for entity-first deduplication and cross-paper consistency."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
import threading

from backend.ontology.property_types import (
    BFO_CONTINUANT,
    BFO_INDEPENDENT_CONTINUANT,
    BFO_MATERIAL_ENTITY,
    BFO_OCCURRENT,
    BFO_PROCESS,
    BFO_SDC,
    PATO_CHARACTERISTIC,
)
from backend.shared.storage import utc_now
from backend.shared.text import normalize_entity_label

CANONICAL_REGISTRY_VERSION = 1

_SYN_QUALIFIER_RE = re.compile(r'\s*\((?:exact|narrow|broad|related)\)\s*$', re.I)


def has_incomplete_components(binding: dict | None) -> bool:
    """Return True only when trait component metadata marks the grounding incomplete or partial."""
    comp = (binding or {}).get('components')
    return isinstance(comp, dict) and comp.get('grounding_completeness') != 'complete'


def required_bfo_bucket(required_ancestors) -> str:
    """Collapse required BFO upper types into a discrete compatibility bucket."""
    req = set(required_ancestors or ())
    if req & {BFO_PROCESS, BFO_OCCURRENT}:
        return 'process'
    if req & {PATO_CHARACTERISTIC, BFO_SDC}:
        return 'characteristic'
    if BFO_MATERIAL_ENTITY in req:
        return 'material'
    if req & {BFO_CONTINUANT, BFO_INDEPENDENT_CONTINUANT}:
        return 'continuant'
    return 'any'


def bfo_buckets_for_ancestors(ancestors) -> list[str]:
    """Return all BFO buckets satisfied by a class's full ancestor set."""
    anc = set(ancestors or ())
    buckets = ['any']
    if anc & {BFO_PROCESS, BFO_OCCURRENT}:
        buckets.append('process')
    if anc & {PATO_CHARACTERISTIC, BFO_SDC}:
        buckets.append('characteristic')
    if BFO_MATERIAL_ENTITY in anc:
        buckets.append('material')
    if anc & {BFO_CONTINUANT, BFO_INDEPENDENT_CONTINUANT}:
        buckets.append('continuant')
    return buckets


def _clean_synonym(value: str) -> str:
    return _SYN_QUALIFIER_RE.sub('', ' '.join(str(value or '').split())).strip()


def _curie_from_iri(iri: str) -> str:
    tail = iri.rsplit('/', 1)[-1]
    if iri.startswith('http://identifiers.org/hgnc/'):
        return f'HGNC:{tail}'
    if iri.startswith('http://identifiers.org/ncbigene/'):
        return f'NCBIGene:{tail}'
    return tail.replace('_', ':', 1) if '/obo/' in iri and '_' in tail else tail


def _dedupe_preserve(items) -> list[str]:
    seen = set()
    out = []
    for item in items:
        s = ' '.join(str(item or '').split()).strip()
        if not s:
            continue
        k = s.casefold()
        if k not in seen:
            seen.add(k)
            out.append(s)
    return out


class CanonicalEntityRegistry:
    """Persistent SKOS canonical entity and broader-phrase registry."""

    def __init__(self, path: Path | str, data: dict | None = None):
        self.path = Path(path)
        self._lock = threading.RLock()
        payload = data if isinstance(data, dict) else {}
        self.data = {
            'version': CANONICAL_REGISTRY_VERSION,
            'updated_at': payload.get('updated_at') or utc_now(),
            'entries': dict(payload.get('entries') or {}),
            'broader_entries': dict(payload.get('broader_entries') or {}),
            'entity_cards': dict(payload.get('entity_cards') or {}),
        }

    @classmethod
    def load(cls, path: Path | str) -> CanonicalEntityRegistry:
        target = Path(path)
        if not target.is_file():
            return cls(target)
        try:
            raw = json.loads(target.read_text(encoding='utf-8'))
            if not isinstance(raw, dict):
                return cls(target)
            return cls(target, raw)
        except Exception:
            return cls(target)

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.data['version'] = CANONICAL_REGISTRY_VERSION
            self.data['updated_at'] = utc_now()
            tmp = self.path.with_suffix('.json.tmp')
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
            tmp.replace(self.path)

    def lookup(
        self,
        domain: str | None,
        mention: str,
        *,
        required_ancestors=(),
        allowed_sources=None,
        source_priority=(),
    ) -> dict | None:
        """Look up an exact SKOS canonical entity first, then exact-phrase broader match."""
        dom = domain or 'default'
        norm = normalize_entity_label(mention)
        if not norm:
            return None
        bucket = required_bfo_bucket(required_ancestors)
        allowed_set = set(allowed_sources) if allowed_sources is not None else None
        prio = list(source_priority or ())
        prio_len = len(prio)

        def source_ok(entry: dict) -> bool:
            if allowed_set is None:
                return True
            src = entry.get('source')
            return bool(src and src in allowed_set)

        def prio_rank(entry: dict) -> int:
            src = entry.get('source')
            return prio.index(src) if src in prio else prio_len

        with self._lock:
            exact_matches = []
            for key, entry in self.data['entries'].items():
                if entry.get('domain') != dom:
                    continue
                if not source_ok(entry):
                    continue
                buckets = set(entry.get('bfo_buckets') or ('any',))
                if bucket != 'any' and bucket not in buckets:
                    continue
                pref_norm = normalize_entity_label(entry.get('prefLabel'))
                alt_norms = {normalize_entity_label(s) for s in entry.get('altLabels') or ()}
                hidden_norms = {normalize_entity_label(s) for s in entry.get('hiddenLabels') or ()}
                if norm == pref_norm:
                    label_tier = 0
                elif norm in alt_norms or norm in hidden_norms:
                    label_tier = 1
                else:
                    continue
                exact_matches.append((
                    0 if entry.get('manual_override') else 1,
                    label_tier,
                    prio_rank(entry),
                    entry.get('iri', ''),
                    key,
                    entry,
                ))

            if exact_matches:
                exact_matches.sort(key=lambda item: item[:5])
                _, _, _, _, hit_key, hit_entry = exact_matches[0]
                return {'_entry_kind': 'entries', '_registry_key': hit_key, **deepcopy(hit_entry)}

            cross_domain_exact = []
            for key, entry in self.data['entries'].items():
                if entry.get('domain') == dom:
                    continue
                if not source_ok(entry):
                    continue
                buckets = set(entry.get('bfo_buckets') or ('any',))
                if bucket != 'any' and bucket not in buckets:
                    continue
                pref_norm = normalize_entity_label(entry.get('prefLabel'))
                alt_norms = {normalize_entity_label(s) for s in entry.get('altLabels') or ()}
                if norm == pref_norm:
                    label_tier = 0
                elif norm in alt_norms:
                    label_tier = 1
                else:
                    continue
                cross_domain_exact.append((
                    0 if entry.get('manual_override') else 1,
                    label_tier,
                    prio_rank(entry),
                    entry.get('iri', ''),
                    key,
                    entry,
                ))

            if cross_domain_exact:
                cross_domain_exact.sort(key=lambda item: item[:5])
                _, _, _, _, hit_key, hit_entry = cross_domain_exact[0]
                return {'_entry_kind': 'entries', '_registry_key': hit_key, **deepcopy(hit_entry)}

            broader_map = self.data['broader_entries']
            candidate_keys = [f'{dom}|{bucket}|{norm}']
            if bucket == 'any':
                for b_key, b_entry in broader_map.items():
                    if b_entry.get('domain') == dom and b_entry.get('normalized_mention') == norm:
                        if source_ok(b_entry):
                            return {'_entry_kind': 'broader_entries', '_registry_key': b_key, **deepcopy(b_entry)}
            else:
                for ck in candidate_keys:
                    b_entry = broader_map.get(ck)
                    if b_entry and source_ok(b_entry):
                        return {'_entry_kind': 'broader_entries', '_registry_key': ck, **deepcopy(b_entry)}
                fb_key = f'{dom}|any|{norm}'
                fb_entry = broader_map.get(fb_key)
                if fb_entry and source_ok(fb_entry) and bucket in set(fb_entry.get('bfo_buckets') or ('any',)):
                    return {'_entry_kind': 'broader_entries', '_registry_key': fb_key, **deepcopy(fb_entry)}
        return None

    def add_hidden_label(
        self,
        entry_kind: str,
        registry_key: str,
        surface_label: str,
        *,
        document_key: str | None = None,
    ) -> bool:
        """Append a newly observed paper surface wording to hiddenLabels if absent."""
        surface = ' '.join(str(surface_label or '').split()).strip()
        if not surface or entry_kind not in {'entries', 'broader_entries'}:
            return False
        with self._lock:
            entry = self.data[entry_kind].get(registry_key)
            if not entry:
                return False
            changed = False
            hidden = list(entry.get('hiddenLabels') or ())
            if surface.casefold() not in {h.casefold() for h in hidden}:
                hidden.append(surface)
                entry['hiddenLabels'] = sorted(hidden, key=str.casefold)
                changed = True
            if document_key:
                seen_docs = list(entry.get('seen_documents') or ())
                if document_key not in seen_docs:
                    seen_docs.append(document_key)
                    entry['seen_documents'] = seen_docs
                    changed = True
            if changed:
                entry['updated_at'] = utc_now()
            return changed

    def get_entity_card(self, domain: str | None, mention: str) -> dict | None:
        """Retrieve a previously built Guide Stage 2 Entity Card if cached for this domain and phrase."""
        dom = domain or 'default'
        norm = normalize_entity_label(mention)
        if not norm:
            return None
        key = f'{dom}|{norm}'
        with self._lock:
            hit = self.data['entity_cards'].get(key)
            if hit and isinstance(hit.get('card'), dict):
                return deepcopy(hit['card'])
        return None

    def record_entity_card(
        self,
        domain: str | None,
        mention: str,
        card: dict,
        *,
        document_key: str | None = None,
    ) -> dict:
        """Persist a Guide Stage 2 Entity Card cleanly keyed by (domain, normalized mention)."""
        dom = domain or 'default'
        norm = normalize_entity_label(mention)
        key = f'{dom}|{norm}'
        now = utc_now()
        with self._lock:
            existing = self.data['entity_cards'].get(key) or {}
            docs = list(existing.get('seen_documents') or ())
            if document_key and document_key not in docs:
                docs.append(document_key)
            rec = {
                'domain': dom,
                'normalized_mention': norm,
                'mention': ' '.join(str(mention or '').split()).strip(),
                'card': deepcopy(card),
                'seen_documents': docs,
                'updated_at': now,
            }
            self.data['entity_cards'][key] = rec
            return deepcopy(rec)

    def record(
        self,
        domain: str | None,
        mention: str,
        binding: dict,
        *,
        inventory=None,
        catalog=None,
        document_key: str | None = None,
        required_ancestors=(),
        source_mention: str | None = None,
        entity_card: dict | None = None,
    ) -> dict | None:
        """Record an exact or broader resolved ontology binding into the registry."""
        iri = binding.get('iri')
        mapping = binding.get('mapping')
        if not iri or mapping not in {'exact', 'broader'}:
            return None
        if binding.get('under_review') or has_incomplete_components(binding):
            return None

        dom = domain or 'default'
        inv_term = None
        if inventory is not None and hasattr(inventory, 'get_term'):
            try:
                inv_term = inventory.get_term(iri)
            except Exception:
                inv_term = None
        retrieved = binding.get('retrieved_term') or {}
        cat_term = (getattr(catalog, 'terms', None) or {}).get(iri, {}) if catalog is not None else {}

        pref_label = (
            (inv_term or {}).get('label')
            or retrieved.get('label')
            or binding.get('label')
            or cat_term.get('label')
            or _curie_from_iri(iri)
        )
        raw_syns = (
            list((inv_term or {}).get('exact_synonyms') or ())
            or list(retrieved.get('exact_synonyms') or ())
            or list(cat_term.get('exact_synonyms') or ())
        )
        alt_labels = [
            syn for syn in _dedupe_preserve(_clean_synonym(s) for s in raw_syns)
            if syn.casefold() != str(pref_label).casefold()
        ]
        surface_candidates = _dedupe_preserve([mention, source_mention])

        source = (
            ((inv_term or {}).get('sources') or [None])[0]
            or retrieved.get('source')
            or cat_term.get('source')
            or (cat_term.get('sources') or [None])[0]
        )

        ancestors = list(binding.get('verified_ancestor_iris') or ())
        if not ancestors and inventory is not None and catalog is not None and hasattr(inventory, 'lineage'):
            try:
                ancestors = list(inventory.lineage(catalog, iri))
            except Exception:
                ancestors = []
        elif not ancestors and catalog is not None:
            try:
                from backend.ontology.property_types import class_ancestors
                ancestors = list(class_ancestors(catalog, iri))
            except Exception:
                ancestors = []
        bfo_buckets = bfo_buckets_for_ancestors(ancestors)
        canonical_iri = binding.get('canonical_iri') or (
            catalog.canonical_equivalent(iri) if catalog is not None and hasattr(catalog, 'canonical_equivalent') else iri
        )
        curie = (inv_term or {}).get('id') or _curie_from_iri(iri)
        upper_types = list(retrieved.get('upper_types') or ())
        denotation = binding.get('denotation') or 'concept'
        now = utc_now()

        with self._lock:
            if mapping == 'exact':
                key = f'{dom}|{iri}'
                existing = self.data['entries'].get(key)
                if existing and existing.get('manual_override'):
                    hidden = sorted(_dedupe_preserve([*(existing.get('hiddenLabels') or ()), *surface_candidates]), key=str.casefold)
                    existing['hiddenLabels'] = hidden
                    if document_key:
                        docs = list(existing.get('seen_documents') or ())
                        if document_key not in docs:
                            docs.append(document_key)
                            existing['seen_documents'] = docs
                    existing['updated_at'] = now
                    return deepcopy(existing)

                card_alts = []
                if isinstance(entity_card, dict):
                    for pair_key in ('alt_names', 'scientific_name'):
                        pair = entity_card.get(pair_key)
                        if isinstance(pair, list) and len(pair) == 2:
                            card_alts.extend(s for s in (*pair[0], *pair[1]) if 1 < len(str(s).strip()) <= 60)
                merged_alts = sorted(
                    [s for s in _dedupe_preserve([*(existing or {}).get('altLabels', ()), *alt_labels, *card_alts])
                     if s.casefold() != str(pref_label).casefold()],
                    key=str.casefold,
                )
                merged_hidden = sorted(
                    _dedupe_preserve([*(existing or {}).get('hiddenLabels', ()), *surface_candidates]),
                    key=str.casefold,
                )
                merged_buckets = sorted(set((existing or {}).get('bfo_buckets') or ()) | set(bfo_buckets))
                seen_docs = list((existing or {}).get('seen_documents') or ())
                if document_key and document_key not in seen_docs:
                    seen_docs.append(document_key)
                saved_card = deepcopy(entity_card) if isinstance(entity_card, dict) else deepcopy((existing or {}).get('entity_card'))
                entry = {
                    'domain': dom,
                    'iri': iri,
                    'canonical_iri': canonical_iri,
                    'curie': curie,
                    'source': source or (existing or {}).get('source'),
                    'prefLabel': pref_label,
                    'altLabels': merged_alts,
                    'hiddenLabels': merged_hidden,
                    'mapping': 'exact',
                    'denotation': denotation,
                    'upper_types': upper_types or list((existing or {}).get('upper_types') or ()),
                    'bfo_buckets': merged_buckets,
                    'manual_override': False,
                    'first_seen_document': (existing or {}).get('first_seen_document') or document_key,
                    'seen_documents': seen_docs,
                    'updated_at': now,
                    **({'entity_card': saved_card} if saved_card else {}),
                }
                self.data['entries'][key] = entry
                return deepcopy(entry)

            norm = normalize_entity_label(mention)
            bucket = required_bfo_bucket(required_ancestors)
            key = f'{dom}|{bucket}|{norm}'
            existing = self.data['broader_entries'].get(key)
            if existing and existing.get('manual_override'):
                hidden = sorted(_dedupe_preserve([*(existing.get('hiddenLabels') or ()), *surface_candidates]), key=str.casefold)
                existing['hiddenLabels'] = hidden
                if document_key:
                    docs = list(existing.get('seen_documents') or ())
                    if document_key not in docs:
                        docs.append(document_key)
                        existing['seen_documents'] = docs
                existing['updated_at'] = now
                return deepcopy(existing)

            seen_docs = list((existing or {}).get('seen_documents') or ())
            if document_key and document_key not in seen_docs:
                seen_docs.append(document_key)
            merged_hidden = sorted(
                _dedupe_preserve([*(existing or {}).get('hiddenLabels', ()), *surface_candidates]),
                key=str.casefold,
            )
            saved_card = deepcopy(entity_card) if isinstance(entity_card, dict) else deepcopy((existing or {}).get('entity_card'))
            entry = {
                'domain': dom,
                'bfo_bucket': bucket,
                'normalized_mention': norm,
                'iri': iri,
                'canonical_iri': canonical_iri,
                'curie': curie,
                'source': source,
                'prefLabel': pref_label,
                'altLabels': sorted(alt_labels, key=str.casefold),
                'hiddenLabels': merged_hidden,
                'mapping': 'broader',
                'denotation': denotation,
                'reason': binding.get('reason') or '',
                'upper_types': upper_types,
                'bfo_buckets': sorted(set(bfo_buckets)),
                'manual_override': False,
                'first_seen_document': (existing or {}).get('first_seen_document') or document_key,
                'seen_documents': seen_docs,
                'updated_at': now,
                **({'entity_card': saved_card} if saved_card else {}),
            }
            self.data['broader_entries'][key] = entry
            return deepcopy(entry)

    def stats(self) -> dict[str, int]:
        with self._lock:
            entries = self.data['entries'].values()
            broader = self.data['broader_entries'].values()
            return {
                'exact_entities': len(entries),
                'broader_phrases': len(broader),
                'entity_cards': len(self.data['entity_cards']),
                'total_alt_labels': sum(len(e.get('altLabels') or ()) for e in entries),
                'total_hidden_labels': (
                    sum(len(e.get('hiddenLabels') or ()) for e in entries)
                    + sum(len(e.get('hiddenLabels') or ()) for e in broader)
                ),
                'manual_overrides': (
                    sum(1 for e in entries if e.get('manual_override'))
                    + sum(1 for e in broader if e.get('manual_override'))
                ),
            }
