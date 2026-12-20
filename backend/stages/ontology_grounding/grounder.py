"""Ground assertions in batches; retain occurrence identities and exact evidence."""
import json
from copy import deepcopy

from backend.providers.llm import LLMResponseError
from backend.providers.structured_output import StructuredOutputError
from backend.shared.storage import stable_hash, utc_now, read_jsonl, file_hash
from backend.shared.artifacts import save_rows
from backend.shared.cancellation import check_cancelled
from backend.stages.ontology_grounding.contract import ENTITY_SYSTEM, SYSTEM, packet_schema, check_response
from backend.stages.ontology_grounding import rows as row_protocol
from backend.ontology.signatures import claim_signature
from backend.ontology.policies import ENTITY_GROUNDING_POLICY, GROUNDING_POLICY
from backend.ontology.inventory_policy import POLICY as INVENTORY_POLICY
from backend.stages.ontology_grounding.scheduling import run_packets
from backend.stages.ontology_grounding.grouping import (
    CONSISTENCY_POLICY, GROUPING_POLICY, PREVIOUS_CONSISTENCY_POLICY, evidence_groups, flag_consistency, group_signature,
)
from backend.domain.extraction_review import extraction_warnings, refresh_eligibility, REVIEW_POLICY, ELIGIBILITY_POLICY
from backend.domain.classification import CLASSIFICATION_POLICY
from backend.ontology.usage import ANNOTATION_POLICY, USAGE_POLICY, ANNOTATION_PROJECTION_POLICY
from backend.ontology.property_types import (
    PROPERTY_TYPE_POLICY,
    VERIFIABLE_UPPER_IRIS,
    check_property_types,
    class_ancestors,
    effective_property_restrictions,
)
from backend.stages.claim_extraction.contract import (
    CLOSED_PREDICATE_SET_VERSION,
    closed_predicate_whitelist_digest,
    uses_entity_only_grounding,
)
from backend.stages.ontology_grounding.vocabulary import catalog_term_map
from backend.stages.ontology_grounding.shortlists import cultivar_definitions, lexical_properties, treatment_candidates
from backend.domain.abbreviations import collect_definitions, relevant_definitions, expand_claim_names, VERSION as ABBREVIATIONS_VERSION
from backend.domain.paper_domains import (
    allowed_ontology_sources,
    domain_metadata,
    domain_ontology_priority,
    grounding_scope_profile,
    normalize_paper_domain,
)
from backend.stages.ontology_grounding.canonical_registry import (
    CANONICAL_REGISTRY_VERSION,
    CanonicalEntityRegistry,
    has_incomplete_components,
    normalize_entity_label,
    required_bfo_bucket,
)
from backend.stages.ontology_grounding.entity_enrichment import (
    enrich_entity,
    enrichment_search_queries,
)
from backend.stages.ontology_grounding.source_context import definition_contexts, POLICY as DEFINITION_CONTEXT_POLICY

CLASS_SELECTION_POLICY = 'all-approved-classes-v1'
OBSERVATION_NOTE = ('\nFor a record with measured_comparison, ground the reported group or condition and measured trait '
                    'independently. The record has no fixed property. Preserve the source comparison and its uncertainty.')


def _bounded_reading_context(claim):
    reading = claim.get('source_reading_context') or claim.get('source_context_packet')
    if not reading:
        return None
    evidence_nums = claim.get('source_evidence_sentence_numbers') or []
    if evidence_nums and '\n' in reading:
        allowed = {n for num in evidence_nums for n in range(num - 3, num + 4)}
        lines = [line for line in reading.splitlines()
                 if line.startswith('[') and line[1:].split(']', 1)[0].isdigit()
                 and int(line[1:].split(']', 1)[0]) in allowed]
        if lines:
            return '\n'.join(lines)
    return reading


def _fixed_property_entry(catalog, relation_meta, claim):
    fixed_iri = claim['proposed_relation_iri']
    term = catalog.terms.get(fixed_iri, {})
    entry = {
        'alias': claim.get('predicate_alias'),
        'iri': fixed_iri,
        'id': claim.get('proposed_relation_id') or fixed_iri.rsplit('/', 1)[-1],
        'label': relation_meta.get('label') or term.get('label'),
    }
    for field in ('definition', 'usage_notes', 'comments', 'domain', 'range', 'parent_properties', 'inverse_of'):
        if relation_meta.get(field):
            entry[field] = deepcopy(relation_meta[field])
    entry['proposed_mapping'] = claim.get('proposed_relation_mapping', 'exact')
    if claim.get('proposed_relation_detail_loss'):
        entry['proposed_detail_loss'] = list(claim['proposed_relation_detail_loss'])
    return entry


def _compatible_aliases(choices, lineages_by_alias, required_iris, unsupported):
    if unsupported:
        return []
    req = set(required_iris or ())
    if not req:
        return list(choices)
    return [alias for alias in choices if req <= lineages_by_alias[alias]]


def _closed_relation_issue_no_inventory(catalog, candidate, bindings, iri, mapping):
    if not (bindings['subject'].get('iri') and bindings['object'].get('iri')):
        return 'Binary fixed property requires resolved subject and object endpoints.'
    if candidate.get('passive_role_reversal_verified') is False:
        return 'Passive source wording was not reversed into forward subject -> object order.'
    reqs = effective_property_restrictions(catalog, iri)
    requires_types = bool(reqs['domain'] or reqs['range'] or reqs['unsupported_domain'] or reqs['unsupported_range'])
    status = check_property_types({'bindings': {**bindings, 'relation': {'iri': iri, 'mapping': mapping}}}, catalog)['status']
    if status != 'compatible' and not (status == 'not_applicable' and not requires_types):
        return f'The proposed property requires verified compatible endpoint types ({status}).'
    return None


def _build_fixed_relation_binding(catalog, candidate, bindings, inventory):
    """Build the fixed closed-predicate binding and check endpoint type compatibility."""
    if candidate.get('measured_comparison'):
        return {
            'iri': None, 'label': None, 'canonical_iri': None, 'mapping': 'unresolved',
            'reason': 'Measured comparison retained as an observation.',
            'fixed_from_extraction': True,
        }
    fixed_iri = candidate['proposed_relation_iri']
    fixed_term = catalog.terms.get(fixed_iri, {})
    allowed = fixed_term.get('allowed_mappings', ('exact', 'broader', 'unresolved'))
    fixed_mapping = candidate.get('proposed_relation_mapping') or 'broader'
    if fixed_mapping not in allowed:
        fixed_mapping = 'broader' if 'broader' in allowed else 'unresolved'
    detail_loss = list(candidate.get('proposed_relation_detail_loss') or [])
    rel_reason = (
        f"Fixed during closed-relation extraction ({candidate.get('predicate_alias') or ''}): "
        f"{fixed_term.get('label') or fixed_iri}"
        + (f" [omits: {', '.join(detail_loss)}]" if detail_loss else '.')
    )
    rel_binding = {
        'iri': fixed_iri,
        'label': fixed_term.get('label'),
        'canonical_iri': catalog.canonical_equivalent(fixed_iri),
        'mapping': fixed_mapping,
        'reason': rel_reason,
        'fixed_from_extraction': True,
        'predicate_alias': candidate.get('predicate_alias'),
        'predicate_set_version': candidate.get('predicate_set_version', CLOSED_PREDICATE_SET_VERSION),
        'candidate_iris': [fixed_iri],
        'candidate_terms': [{
            'iri': fixed_iri,
            'label': fixed_term.get('label'),
            'definition': fixed_term.get('definition', ''),
        }],
    }
    if fixed_mapping == 'unresolved':
        issue = f"Fixed property '{fixed_term.get('label') or fixed_iri}' permits only {list(allowed)}."
    elif inventory is not None:
        issue = inventory.relation_issue(catalog, candidate, bindings, fixed_iri, fixed_mapping)
    else:
        issue = _closed_relation_issue_no_inventory(catalog, candidate, bindings, fixed_iri, fixed_mapping)
    if issue:
        rel_binding['under_review'] = True
        rel_binding['admission_reason'] = issue
    return rel_binding


def _term_payload_from_registry(entry, *, inventory=None, catalog=None):
    iri = entry['iri']
    inv_term = inventory.get_term(iri) if inventory is not None and hasattr(inventory, 'get_term') else None
    cat_term = catalog.terms.get(iri, {}) if catalog is not None else {}
    raw = inv_term or cat_term
    source = (
        entry.get('source')
        or ((inv_term or {}).get('sources') or [None])[0]
        or cat_term.get('source')
        or (cat_term.get('sources') or [None])[0]
    )
    payload = {
        'iri': iri,
        'label': raw.get('label') or entry.get('prefLabel') or iri,
        'definition': raw.get('definition') or '',
        'exact_synonyms': list(raw.get('exact_synonyms') or entry.get('altLabels') or ()),
        'parents': list(raw.get('parents') or ()),
        'kind': 'class',
    }
    if source:
        payload['source'] = source
    if inventory is not None:
        payload['inventory_signature'] = inventory.signature
    if entry.get('upper_types'):
        payload['upper_types'] = list(entry['upper_types'])
    return {k: v for k, v in payload.items() if v not in (None, (), []) or k in {'iri', 'label', 'kind'}}


def _try_registry_binding(claim, role, *, document_key, registry, catalog, inventory, glossary,
                          source_definitions, cultivars, default_paper_domain):
    """Attempt to resolve one claim endpoint deterministically from the SKOS entity registry."""
    expanded = expand_claim_names(claim, glossary)
    claim_domain = normalize_paper_domain(claim.get('paper_domain')) or normalize_paper_domain(default_paper_domain)
    domain_sources = allowed_ontology_sources(claim_domain)
    domain_prio = domain_ontology_priority(claim_domain)
    fixed_iri = claim.get('proposed_relation_iri')
    fixed_reqs = effective_property_restrictions(catalog, fixed_iri) if fixed_iri else None
    req_anc = fixed_reqs['domain' if role == 'subject' else 'range'] if fixed_reqs else ()
    unsupported = fixed_reqs['unsupported_domain' if role == 'subject' else 'unsupported_range'] if fixed_reqs else False
    if unsupported:
        return None
    if (cultivars or {}).get((claim['candidate_id'], role)):
        return None
    if inventory is not None:
        _, setup = treatment_candidates(catalog, expanded, role, glossary, inventory=inventory)
        if setup:
            return None

    mention = expanded[role]
    entry = registry.lookup(
        claim_domain,
        mention,
        required_ancestors=req_anc,
        allowed_sources=domain_sources,
        source_priority=domain_prio,
    )
    if entry is None:
        return None

    iri = entry['iri']
    concept = _term_payload_from_registry(entry, inventory=inventory, catalog=catalog)
    if domain_sources is not None and concept.get('source') not in domain_sources:
        return None
    ancestors = (
        list(inventory.ancestors(catalog, iri)) if inventory is not None
        else list(class_ancestors(catalog, iri))
    )
    if req_anc and not (set(req_anc) <= set(ancestors)):
        return None

    def_records = {}
    def_ids = []
    for record in (source_definitions or {}).get(claim['candidate_id'], {}).get(role, ()):
        cid = 'definition-' + stable_hash(json.dumps(record, sort_keys=True), 24)
        def_records[cid] = record
        def_ids.append(cid)
    methods = ' '.join(def_records[k].get('text', '') for k in def_ids)

    occurrence = 'mention-' + stable_hash(f'{document_key}|{claim["candidate_id"]}|{role}', 32)
    binding = {
        'reason': (entry.get('reason')
                   or f"Reused canonical entity '{entry['prefLabel']}' ({entry.get('curie') or iri}) from SKOS registry."),
        'mapping': entry['mapping'],
        'iri': iri,
        'label': concept.get('label') or entry['prefLabel'],
        'canonical_iri': catalog.canonical_equivalent(iri),
        'denotation': entry.get('denotation') or 'concept',
        'occurrence_id': occurrence,
        'entity_id': occurrence,
        'candidate_iris': [iri],
        'candidate_terms': [concept],
        'retrieved_term': concept,
        'verified_ancestor_iris': ancestors,
        'skos_pref_label': entry['prefLabel'],
        'skos_alt_labels': list(entry.get('altLabels') or ()),
        'skos_hidden_labels': list(entry.get('hiddenLabels') or ()),
        'registry_reused': True,
        'registry_key': entry.get('_registry_key'),
        '_registry_entry_kind': entry.get('_entry_kind'),
    }
    if isinstance(entry.get('entity_card'), dict):
        binding['entity_card'] = deepcopy(entry['entity_card'])
    if inventory is not None:
        claim_item = {
            role: mention,
            'source_evidence_span': claim.get('source_evidence_span', ''),
            'extraction_type_hints': claim.get('extraction_type_hints') or {},
        }
        inventory.admit(claim_item, role, binding, concept, methods)
        if binding.get('mapping') != entry['mapping'] or not binding.get('iri'):
            return None
    return binding


def request_packet(claims, reference, *, glossary=None, source_definitions=None, inventory=None, cultivars=None,
                   default_paper_domain=None, locked_bindings=None, entity_cards=None):
    catalog = getattr(reference, 'catalog', reference)
    entity_only = bool(claims) and all(uses_entity_only_grounding(claim) for claim in claims)
    fixed_iris = {claim['proposed_relation_iri'] for claim in claims if claim.get('proposed_relation_iri')} if entity_only else set()
    selected_props = fixed_iris if entity_only else (set() if inventory else None)
    catalog, terms, core_iris, relations, relation_iris = catalog_term_map(
        reference, selected_properties=selected_props, include_classes=inventory is None)
    core_by_iri = {iri: terms[alias] for alias, iri in core_iris.items()}
    fixed_meta_by_iri = {relation_iris[alias]: meta for alias, meta in relations.items()} if entity_only else {}
    selected_aliases = {}
    shortlisted_properties = set()
    aliases_by_property = {iri: f'R{i}' for i, iri in enumerate(catalog.profile['allowed_object_properties'], 1)}
    if inventory is not None:
        terms = {}
    glossary = collect_definitions(claims) if glossary is None else glossary
    proposals, reading_contexts, definition_records = {}, {}, {}
    for number, claim in enumerate(claims, 1):
        claim = expand_claim_names(claim, glossary)
        key = f'C{number}'
        item = {}
        for k in ('subject', 'subject_context', 'relation', 'object', 'object_context',
                  'qualifiers', 'fcn_claim', 'measured_comparison', 'source_evidence_span', 'source_local_context',
                  'extraction_type_hints', 'source_evidence_section_heading', 'source_section_context'):
            val = claim.get(k)
            if val not in (None, '', {}, []):
                item[k] = deepcopy(val)
        for role in ('subject', 'object'):
            mention = claim.get(f'{role}_source_mention')
            if mention and mention != item.get(role):
                item[f'{role}_source_mention'] = mention
        abbr = relevant_definitions(claim, glossary)
        if abbr:
            item['abbreviation_definitions'] = abbr
        for role, records in (source_definitions or {}).get(claim['candidate_id'], {}).items():
            ids = []
            for record in records:
                context_id = 'definition-' + stable_hash(json.dumps(record, sort_keys=True), 24)
                definition_records[context_id] = deepcopy(record)
                ids.append(context_id)
            if ids:
                item[role + '_definition_context_ids'] = ids
        reading = _bounded_reading_context(claim)
        if reading:
            context_id = 'context-' + stable_hash(str(claim.get('source_document_id', '')) + '|' + reading, 16)
            reading_contexts[context_id] = reading
            item['reading_context_id'] = context_id
        fixed_iri = claim.get('proposed_relation_iri') if entity_only else None
        fixed_reqs = effective_property_restrictions(catalog, fixed_iri) if fixed_iri else None
        if fixed_iri:
            item['fixed_property'] = _fixed_property_entry(catalog, fixed_meta_by_iri.get(fixed_iri, {}), claim)
        claim_domain = normalize_paper_domain(claim.get('paper_domain')) or normalize_paper_domain(default_paper_domain)
        role_cards = {}
        for role in ('subject', 'object'):
            locked = (locked_bindings or {}).get((claim['candidate_id'], role))
            if entity_cards and not (locked and locked.get('iri')):
                dom_key = claim_domain or 'default'
                card = (
                    entity_cards.get((claim['candidate_id'], role))
                    or entity_cards.get((dom_key, normalize_entity_label(item[role])))
                )
                if card:
                    role_cards[role] = card
                    item[role + '_entity_card'] = deepcopy(card)
        if inventory is not None:
            domain_sources = allowed_ontology_sources(claim_domain)
            domain_prio = domain_ontology_priority(claim_domain)
            lineages = {}
            for role in ('subject', 'object'):
                cultivar = (cultivars or {}).get((claim['candidate_id'], role))
                if cultivar:
                    item[role + '_cultivar_source'] = cultivar
                treatment_iris, setup = treatment_candidates(catalog, claim, role, glossary, inventory=inventory)
                if setup:
                    item[role + '_treatment_source'] = setup
                methods = ' '.join(definition_records[k]['text'] for k in item.get(role + '_definition_context_ids', []))
                req_ancestors = fixed_reqs['domain' if role == 'subject' else 'range'] if fixed_reqs else ()
                locked = (locked_bindings or {}).get((claim['candidate_id'], role))
                card = role_cards.get(role)
                if locked and locked.get('iri'):
                    hits = [deepcopy(locked.get('retrieved_term') or _term_payload_from_registry(
                        {'iri': locked['iri'], 'prefLabel': locked.get('label') or locked['iri']},
                        inventory=inventory, catalog=catalog,
                    ))]
                else:
                    eq = enrichment_search_queries(card, item[role]) if card else None
                    hits = inventory.candidates(catalog, item[role], (item.get('extraction_type_hints') or {}).get(role, ''),
                                                item.get('source_evidence_span', ''), abbr, cultivar=cultivar,
                                                treatment_iris=treatment_iris, treatment_source=setup, methods_context=methods,
                                                required_ancestors=req_ancestors, allowed_sources=domain_sources,
                                                source_priority=domain_prio, enrichment_queries=eq)
                choices = []
                lineages[role] = {}
                for term in hits:
                    iri = term['iri']
                    ancestors = set(inventory.lineage(catalog, iri))
                    upper_types = [catalog.terms[upper]['label'] for upper in VERIFIABLE_UPPER_IRIS
                                   if upper in ancestors and upper in catalog.terms]
                    if iri not in selected_aliases:
                        alias = f'T{len(terms) + 1}'
                        selected_aliases[iri] = alias
                        terms[alias] = {**core_by_iri.get(iri, {}), **term}
                        if upper_types:
                            terms[alias]['upper_types'] = upper_types
                    alias = selected_aliases[iri]
                    choices.append(alias)
                    lineages[role][alias] = ancestors
                item[role + '_candidates'] = choices
            if fixed_reqs:
                dom_matches = _compatible_aliases(item['subject_candidates'], lineages['subject'],
                                                  fixed_reqs['domain'], fixed_reqs['unsupported_domain'])
                rng_matches = _compatible_aliases(item['object_candidates'], lineages['object'],
                                                  fixed_reqs['range'], fixed_reqs['unsupported_range'])
                item['domain_compatible_subject_candidates'] = dom_matches
                item['range_compatible_object_candidates'] = rng_matches
                item['verified_relation_endpoint_matches'] = {'subject': dom_matches, 'object': rng_matches}
            elif not entity_only:
                candidates = ([] if item.get('measured_comparison') else lexical_properties(catalog, item['relation'], lineages))
                shortlisted_properties.update(iri for iri, _ in candidates)
                item['relation_candidates'] = [aliases_by_property[iri] for iri, _ in candidates]
                if type_matches := {aliases_by_property[iri]: roles for iri, roles in candidates if roles}:
                    item['verified_relation_endpoint_matches'] = type_matches
        elif fixed_reqs:
            all_aliases = list(terms)
            if locked_bindings:
                iri_to_alias = {iri: alias for alias, iri in core_iris.items()}
                for role in ('subject', 'object'):
                    locked = locked_bindings.get((claim['candidate_id'], role))
                    if locked and locked.get('iri') in iri_to_alias:
                        item[role + '_candidates'] = [iri_to_alias[locked['iri']]]
            subj_aliases = item.get('subject_candidates', all_aliases)
            obj_aliases = item.get('object_candidates', all_aliases)
            static_lineages = {alias: set(class_ancestors(catalog, core_iris[alias])) for alias in all_aliases}
            dom_matches = _compatible_aliases(subj_aliases, static_lineages, fixed_reqs['domain'], fixed_reqs['unsupported_domain'])
            rng_matches = _compatible_aliases(obj_aliases, static_lineages, fixed_reqs['range'], fixed_reqs['unsupported_range'])
            item['domain_compatible_subject_candidates'] = dom_matches
            item['range_compatible_object_candidates'] = rng_matches
            item['verified_relation_endpoint_matches'] = {'subject': dom_matches, 'object': rng_matches}
        proposals[key] = item
    if inventory and not entity_only:
        _, _, _, relations, _ = catalog_term_map(reference, selected_properties=shortlisted_properties)
    batch_domains = [
        dom for c in claims
        if (dom := (normalize_paper_domain(c.get('paper_domain')) or normalize_paper_domain(default_paper_domain)))
    ]
    domain_scope = grounding_scope_profile(batch_domains[0]) if batch_domains else None
    payload = {'scope': domain_scope or {k: catalog.profile[k] for k in ('id', 'crop', 'research_question', 'scope_description')},
               'terms': terms, 'relations': relations, 'reading_contexts': reading_contexts, 'claims': proposals}
    if entity_only:
        payload['entity_only'] = True
    if definition_records:
        payload['definition_contexts'] = definition_records
    def check(answer):
        return check_response(answer, payload)
    return payload, check


def ground_claims(candidates, output, catalog, client, *, encoder=None, batch_size=1, workers=None,
                  emit=lambda *args: None, source_packets=None, include_definitions=True, inventory=None,
                  preserve_unselected=False, canonical_registry_path=None, enrich_entities=False):
    if not 1 <= batch_size <= 3:
        raise ValueError('Ontology grounding batch size must be 1–3 claims')
    workers = workers if workers is not None else getattr(getattr(client, 'settings', None), 'ontology_grounding_workers', 1)
    if not 1 <= workers <= 8:
        raise ValueError('Grounding workers must be 1..8')
    selection_policy = INVENTORY_POLICY if inventory else CLASS_SELECTION_POLICY
    model = getattr(client, 'model', 'configured-grounding-model')
    glossary = collect_definitions(candidates)
    cultivars = cultivar_definitions(candidates, catalog, inventory=inventory) if inventory else {}
    source_file_hash = (file_hash(output / 'extraction_contexts.jsonl')
                        if include_definitions and source_packets is None else None)
    packets_source = (read_jsonl(output / 'extraction_contexts.jsonl')
                      if source_packets is None else source_packets)
    source_definitions = definition_contexts(candidates, packets_source, glossary) if include_definitions else {}
    definitions_signature = stable_hash(json.dumps(source_definitions, sort_keys=True, ensure_ascii=False), 64)
    thinking = getattr(getattr(client, 'settings', None), 'task_thinking', {}).get('pathway_assembly', False)
    wire_format = getattr(getattr(client, 'settings', None), 'ontology_grounding_output_format', 'json')
    if wire_format not in {'tsv', 'json'}:
        raise ValueError('Grounding output format must be tsv or json')
    valid = [c for c in candidates if not c.get('schema_error') and not c.get('superseded_by')]
    scope_path = output / 'document_scope.json'
    doc_domain = None
    if scope_path.is_file():
        try:
            doc_domain = normalize_paper_domain(json.loads(scope_path.read_text(encoding='utf-8')).get('paper_domain'))
        except Exception:
            doc_domain = None
    active_domains = sorted({
        dom for c in valid
        if (dom := (normalize_paper_domain(c.get('paper_domain')) or doc_domain))
    })
    if active_domains:
        src_desc = '; '.join(
            f"{d}: {', '.join((domain_metadata(d) or {}).get('allowed_sources', []))}"
            for d in active_domains
        )
        emit('info', f'Closed domain ontology scope -> {src_desc}')
    closed_flags = {uses_entity_only_grounding(c) for c in valid}
    if len(closed_flags) > 1:
        raise ValueError('Cannot mix closed-relation claims and open-relation claims in one grounding run')
    entity_only_run = bool(valid) and next(iter(closed_flags))
    grounding_policy = ENTITY_GROUNDING_POLICY if entity_only_run else GROUNDING_POLICY
    # Hash the complete instruction template without making cache reuse depend
    # on which neighboring claims happen to share this request's batch.
    if entity_only_run:
        wire_system = (row_protocol.instructions({'entity_only': True, 'claims': {'C': {}}})
                       if wire_format == 'tsv' else ENTITY_SYSTEM)
    else:
        wire_system = row_protocol.instructions({'claims': {'C': {}}}) if wire_format == 'tsv' else SYSTEM
    config_payload = {'catalog': catalog.signature, 'model': model, 'thinking': thinking,
        'inventory_signature': inventory.signature if inventory else None, 'class_selection': selection_policy, 'policy': grounding_policy,
        'grouping': GROUPING_POLICY, 'consistency': CONSISTENCY_POLICY,
        'review_policy': REVIEW_POLICY, 'eligibility_policy': ELIGIBILITY_POLICY,
        'classification_policy': CLASSIFICATION_POLICY,
        'property_type_policy': PROPERTY_TYPE_POLICY,
        'annotation_policy': ANNOTATION_POLICY, 'property_usage_policy': USAGE_POLICY,
        'annotation_projection_policy': ANNOTATION_PROJECTION_POLICY,
        'batch_size': batch_size,
        'input_budget': getattr(getattr(client, 'settings', None), 'pathway_assembly_input_characters', 140000),
        'prompt_sha256': stable_hash(wire_system, 64), 'output_format': wire_format,
        'definition_context_policy': DEFINITION_CONTEXT_POLICY if include_definitions else 'disabled',
        'definition_context_signature': definitions_signature, 'definition_file_sha256': source_file_hash,
        'cultivar_sources': sorted(cultivars.items()), 'abbreviations_version': ABBREVIATIONS_VERSION,
        'abbreviation_definitions': glossary,
        'paper_domains': active_domains}
    if active_domains:
        config_payload['domain_scope_profiles'] = [grounding_scope_profile(d) for d in active_domains]
        config_payload['allowed_ontology_sources'] = {
            d: sorted(allowed_ontology_sources(d) or ()) for d in active_domains
        }
    if entity_only_run:
        config_payload.update({
            'predicate_set_version': CLOSED_PREDICATE_SET_VERSION,
            'predicate_whitelist_sha256': closed_predicate_whitelist_digest(),
        })
        if enrich_entities:
            config_payload['entity_enrichment_policy'] = 'all-entities-v2'
        if any(c.get('measured_comparison') for c in valid):
            config_payload['measured_observation_instructions'] = stable_hash(OBSERVATION_NOTE, 64)
    config = stable_hash(json.dumps(config_payload, sort_keys=True), 64)
    # This policy change only reassesses completed entity decisions. The
    # original model input and every other compatibility check must still match.
    previous_config = stable_hash(json.dumps(
        {**config_payload, 'consistency': PREVIOUS_CONSISTENCY_POLICY}, sort_keys=True), 64) if entity_only_run else None
    path = output / 'ontology_grounding.jsonl'
    registry_enabled = entity_only_run and canonical_registry_path is not None
    canonical_reg = CanonicalEntityRegistry.load(canonical_registry_path) if registry_enabled else None
    old = {r['candidate_id']: r for r in read_jsonl(path)}
    rows, pending = [], []
    groups = evidence_groups(valid, batch_size)
    signatures = {c['candidate_id']: group_signature(group) for group in groups for c in group}
    for candidate in candidates:
        if candidate.get('schema_error') or candidate.get('superseded_by'):
            continue
        signature = claim_signature(candidate)
        previous = old.get(candidate['candidate_id'])
        reg_version_ok = (not registry_enabled) or previous and previous.get('canonical_registry_version') == CANONICAL_REGISTRY_VERSION
        if (previous and reg_version_ok
                and previous.get('claim_signature') == signature and previous.get('catalog_signature') == catalog.signature
                and previous.get('group_signature') == signatures[candidate['candidate_id']]
                and (previous.get('config_signature') == config
                     or (previous_config and previous.get('config_signature') == previous_config
                         and previous.get('consistency_policy') == PREVIOUS_CONSISTENCY_POLICY))):
            rows.append({**previous, 'config_signature': config})
        else:
            pending.append(candidate)
    if canonical_reg is not None and rows:
        reg_changed = False
        for r in rows:
            if r.get('scope') != 'in_scope' or any(w.get('role') for w in (r.get('mapping_review_warnings') or ())):
                continue
            c = r['original_claim']
            c_exp = expand_claim_names(c, glossary)
            dom = normalize_paper_domain(c.get('paper_domain')) or doc_domain
            f_iri = c.get('proposed_relation_iri')
            f_reqs = effective_property_restrictions(catalog, f_iri) if f_iri else None
            for role in ('subject', 'object'):
                req = f_reqs['domain' if role == 'subject' else 'range'] if f_reqs else ()
                if canonical_reg.record(
                    dom, c_exp[role], r['bindings'][role],
                    inventory=inventory, catalog=catalog, document_key=output.name,
                    required_ancestors=req, source_mention=c.get(role + '_source_mention') or c.get(role),
                ):
                    reg_changed = True
        if reg_changed:
            canonical_reg.save()
    emit('info', f'Ontology grounding: {len(rows)} compatible results reused; {len(pending)} claims pending')
    # Preserve old signatures until each replacement is durably completed.
    persisted = dict(old)
    pending_ids = {c['candidate_id'] for c in pending}
    if not registry_enabled:
        for group in groups:
            if any(c['candidate_id'] in pending_ids for c in group):
                pending_ids.update(c['candidate_id'] for c in group)
    rows = [r for r in rows if r['candidate_id'] not in pending_ids]
    completed_rows = {r['candidate_id']: r for r in rows}
    locked_bindings = {}
    active_cards = {}
    reused_claim_count = 0
    llm_claim_count = 0
    enriched_count = 0
    card_cache_count = 0

    def _collect_snippets(target_norm: str) -> list[str]:
        snippets = []
        seen_snips = set()
        for c_row in valid:
            c_exp = expand_claim_names(c_row, glossary)
            if any(normalize_entity_label(c_exp[r]) == target_norm for r in ('subject', 'object')):
                span = ' '.join(str(c_row.get('source_evidence_span') or '').split()).strip()
                if span and span not in seen_snips:
                    seen_snips.add(span)
                    snippets.append(span)
                if len(snippets) >= 3:
                    break
        return snippets

    def _ensure_entity_card(dom: str | None, raw_mention: str, binding: dict | None = None) -> tuple[dict | None, bool]:
        nonlocal enriched_count, card_cache_count
        if canonical_reg is None:
            return None, False
        dom_key = dom or 'default'
        norm_mention = normalize_entity_label(raw_mention)
        if not norm_mention:
            return None, False
        card_key = (dom_key, norm_mention)
        if card_key in active_cards:
            card = active_cards[card_key]
            if binding is not None and not isinstance(binding.get('entity_card'), dict):
                binding['entity_card'] = deepcopy(card)
            return card, False
        if isinstance((binding or {}).get('entity_card'), dict):
            card = deepcopy(binding['entity_card'])
            active_cards[card_key] = card
            card_cache_count += 1
            return card, False
        cached = canonical_reg.get_entity_card(dom, raw_mention)
        if cached is not None:
            active_cards[card_key] = cached
            card_cache_count += 1
            if binding is not None:
                binding['entity_card'] = deepcopy(cached)
            return cached, False
        try:
            card = enrich_entity(client, raw_mention, _collect_snippets(norm_mention), domain=dom)
        except Exception as exc:
            emit('warning', f"Entity enrichment skipped for '{raw_mention}': {exc}")
            return None, False
        canonical_reg.record_entity_card(dom, raw_mention, card, document_key=output.name)
        active_cards[card_key] = card
        enriched_count += 1
        if binding is not None:
            binding['entity_card'] = deepcopy(card)
            entry_kind = binding.get('_registry_entry_kind')
            reg_key = binding.get('registry_key')
            if entry_kind and reg_key:
                entry = canonical_reg.data.get(entry_kind, {}).get(reg_key)
                if isinstance(entry, dict) and not isinstance(entry.get('entity_card'), dict):
                    entry['entity_card'] = deepcopy(card)
        return card, True

    def _sync_skos_hidden_for_reused(candidate, binding, role):
        entry_kind = binding.pop('_registry_entry_kind', None)
        reg_key = binding.get('registry_key')
        if canonical_reg is None or not entry_kind or not reg_key:
            return
        expanded = expand_claim_names(candidate, glossary)
        for surface in (expanded.get(role), candidate.get(role), candidate.get(role + '_source_mention')):
            if surface:
                canonical_reg.add_hidden_label(entry_kind, reg_key, surface, document_key=output.name)
        entry = canonical_reg.data.get(entry_kind, {}).get(reg_key)
        if entry:
            binding['skos_hidden_labels'] = list(entry.get('hiddenLabels') or ())

    def _record_clean_findings(record):
        if canonical_reg is None or record.get('scope') != 'in_scope':
            return
        cand = record['original_claim']
        exp = expand_claim_names(cand, glossary)
        dom = normalize_paper_domain(cand.get('paper_domain')) or doc_domain
        f_iri = cand.get('proposed_relation_iri')
        f_reqs = effective_property_restrictions(catalog, f_iri) if f_iri else None
        warned = {w.get('role') for w in (record.get('mapping_review_warnings') or ())}
        changed = False
        for role in ('subject', 'object'):
            b = record['bindings'][role]
            dom_key = dom or 'default'
            role_norm = normalize_entity_label(exp[role])
            role_card = active_cards.get((dom_key, role_norm)) or canonical_reg.get_entity_card(dom, exp[role])
            if isinstance(role_card, dict) and not isinstance(b.get('entity_card'), dict):
                b['entity_card'] = deepcopy(role_card)
            if role in warned or b.get('under_review') or has_incomplete_components(b):
                continue
            if b.get('mapping') not in {'exact', 'broader'} or not b.get('iri'):
                continue
            req = f_reqs['domain' if role == 'subject' else 'range'] if f_reqs else ()
            entry = canonical_reg.record(
                dom, exp[role], b,
                inventory=inventory, catalog=catalog, document_key=output.name,
                required_ancestors=req, source_mention=cand.get(role + '_source_mention') or cand.get(role),
                entity_card=role_card,
            )
            if entry:
                b['skos_pref_label'] = entry['prefLabel']
                b['skos_alt_labels'] = list(entry.get('altLabels') or ())
                b['skos_hidden_labels'] = list(entry.get('hiddenLabels') or ())
                card = role_card if isinstance(role_card, dict) else entry.get('entity_card')
                if isinstance(card, dict):
                    b['entity_card'] = deepcopy(card)
                changed = True
        if changed:
            canonical_reg.save()

    def _build_registry_only_record(candidate, subj_binding, obj_binding, rel_binding):
        document_key = output.name
        abbr = relevant_definitions(expand_claim_names(candidate, glossary), glossary)
        record = {
            'candidate_id': candidate['candidate_id'],
            'document_key': document_key,
            'claim_signature': claim_signature(candidate),
            'config_signature': config,
            'group_signature': signatures[candidate['candidate_id']],
            'grouping_policy': GROUPING_POLICY,
            'group_size_limit': batch_size,
            'input_signature': stable_hash(json.dumps({'registry_reuse': True, 'candidate_id': candidate['candidate_id'],
                                                      'subject': subj_binding['iri'], 'object': obj_binding['iri']}, sort_keys=True), 64),
            'extraction_warnings': extraction_warnings(candidate),
            'catalog_signature': catalog.signature,
            'scope_id': catalog.profile['id'],
            'created_at': utc_now(),
            'scope': 'in_scope',
            'scope_reason': 'Reused verified canonical entity bindings from registry.',
            'abbreviation_definitions': abbr,
            'source_definition_context': deepcopy(source_definitions.get(candidate['candidate_id'], {})),
            'definition_context_policy': DEFINITION_CONTEXT_POLICY if include_definitions else 'disabled',
            'definition_context_signature': definitions_signature,
            'definition_file_sha256': source_file_hash,
            'bindings': {'subject': subj_binding, 'object': obj_binding, 'relation': rel_binding},
            'original_claim': deepcopy(candidate),
            'mapping_review': 'model_proposed',
            'scientific_validation': 'not_assessed',
            'policy': grounding_policy,
            'model': model,
            'thinking': thinking,
            'classification_policy': CLASSIFICATION_POLICY,
            'annotation_policy': ANNOTATION_POLICY,
            'property_usage_policy': USAGE_POLICY,
            'annotation_projection_policy': ANNOTATION_PROJECTION_POLICY,
            'property_type_policy': PROPERTY_TYPE_POLICY,
            'class_selection_policy': selection_policy,
            'inventory_signature': inventory.signature if inventory else None,
            'model_provenance': 'canonical_registry',
            'provider_request_id': None,
            'response_artifact': None,
            'response_format': 'json',
            'output_protocol': 'canonical-registry-reuse-v1',
            'resolved_model': model,
            'canonical_registry_reuse': True,
            'canonical_registry_version': CANONICAL_REGISTRY_VERSION,
        }
        previous = old.get(candidate['candidate_id'])
        if previous and previous.get('claim_signature') == record['claim_signature']:
            if previous.get('extraction_review'):
                record['extraction_review'] = deepcopy(previous['extraction_review'])
                record['review_history'] = deepcopy(previous.get('review_history', []))
        refresh_eligibility(record, catalog)
        return record

    def _endpoint_key(candidate, role):
        expanded = expand_claim_names(candidate, glossary)
        dom = normalize_paper_domain(candidate.get('paper_domain')) or doc_domain or 'default'
        f_iri = candidate.get('proposed_relation_iri')
        f_reqs = effective_property_restrictions(catalog, f_iri) if f_iri else None
        req = f_reqs['domain' if role == 'subject' else 'range'] if f_reqs else ()
        return (dom, normalize_entity_label(expanded[role]), required_bfo_bucket(req))

    def prepare_packet(batch, number, label):
        payload, check = request_packet(batch, catalog, glossary=glossary, source_definitions=source_definitions,
                                        inventory=inventory, cultivars=cultivars, default_paper_domain=doc_domain,
                                        locked_bindings=locked_bindings if registry_enabled else None,
                                        entity_cards=active_cards if (registry_enabled and enrich_entities) else None)
        schema = packet_schema(payload) if wire_format == 'json' else None
        system = (row_protocol.instructions(payload) if wire_format == 'tsv'
                  else (ENTITY_SYSTEM if payload.get('entity_only') else SYSTEM))
        if payload.get('entity_only') and any(c.get('measured_comparison') for c in batch):
            system += OBSERVATION_NOTE
        user = json.dumps(payload, ensure_ascii=False)
        budget = getattr(getattr(client, 'settings', None), 'pathway_assembly_input_characters', 140000)
        if len(system) + len(user) + (len(json.dumps(schema)) if schema else 0) > budget:
            if len(batch) == 1:
                raise ValueError('One grounding claim and its exact context exceed the input budget; evidence was not truncated')
            return None
        return {'number': number, 'batch': batch, 'payload': payload, 'check': check,
                'schema': schema, 'system': system, 'user': user, 'label': label}

    def packets():
        scheduled, number = 0, 0
        while batches:
            check_cancelled()
            batch = batches.pop(0)
            label = f'ontology grounding: {catalog.profile["id"]}; claims {scheduled + 1}-{scheduled + len(batch)}'
            packet = prepare_packet(batch, number + 1, label)
            if packet is None:
                middle = len(batch) // 2
                batches[:0] = [batch[:middle], batch[middle:]]
                continue
            number += 1
            emit('stage', f'Ontology grounding: batch {number}; {len(batch)} evidence-linked claims')
            yield packet
            scheduled += len(batch)

    def recover(packet, error):
        batch = packet['batch']
        if len(batch) == 1 or not isinstance(error, (LLMResponseError, StructuredOutputError)):
            return ()
        emit('warning', f'Ontology grounding: batch {packet["number"]} returned an invalid response. '
             f'Retrying its {len(batch)} claims individually with their own candidate lists.')
        return [prepare_packet([candidate], packet['number'],
                               f'{packet["label"]}; individual retry {i}/{len(batch)}')
                for i, candidate in enumerate(batch, 1)]

    def assess(packet):
        batch, payload, check = packet['batch'], packet['payload'], packet['check']
        document_key = output.name
        if hasattr(client, 'set_request_context'):
            client.set_request_context({'stage': 'ontology_grounding', 'claim_count': len(batch),
                                        'split_on_invalid_response': len(batch) > 1})
        user = packet['user']
        options = {'max_tokens': 12000, 'answer_token_hint': 100 + 400 * len(batch), 'request_label': packet['label']}
        if wire_format == 'tsv':
            text = client.chat_text(packet['system'], user,
                response_check=lambda text: row_protocol.parse_rows(text, payload), **options)
            answer = row_protocol.parse_rows(text, payload)
        else:
            answer = client.chat_json(packet['system'], user, json_schema=packet['schema'], response_check=check, **options)
        check(answer)
        selections = {row['claim_id']: row for row in answer['results']}
        records = []
        metrics = getattr(client, 'last_request_metrics', None) or {}
        actual_model = metrics.get('request_model') or metrics.get('model') or getattr(client, 'model', model)
        if actual_model != model:
            raise ValueError(f'Grounding response came from {actual_model}, but the configured primary is {model}; '
                             'the response was not saved as a primary-model judgement')
        relation_iris = {f'R{i}': iri for i, iri in enumerate(catalog.profile['allowed_object_properties'], 1)}
        if inventory:
            term_iris = {alias: term['iri'] for alias, term in payload['terms'].items()}
        else:
            _, _, term_iris, _, _ = catalog_term_map(catalog)
        entity_packet = bool(payload.get('entity_only'))
        for n, candidate in enumerate(batch, 1):
            claim_key = f'C{n}'
            selection = selections[claim_key]
            bindings = {}
            roles = ('subject', 'object') if entity_packet else ('subject', 'object', 'relation')
            for role in roles:
                result = deepcopy(selection[role])
                alias = result.pop('term')
                iri_map = relation_iris if role == 'relation' else term_iris
                iri = iri_map.get(alias) if alias else None
                concept = catalog.terms.get(iri, {}) if iri else {}
                if inventory and role != 'relation' and alias:
                    concept = payload['terms'][alias]
                result.update(iri=iri, label=concept.get('label'))
                result['canonical_iri'] = catalog.canonical_equivalent(iri) if iri else None
                if role != 'relation':
                    # Normalize the validated wire shape into the existing stored
                    # binding; the classification remains the model's decision.
                    result['denotation'] = selection[role + '_denotation']
                    occurrence = 'mention-' + stable_hash(f'{document_key}|{candidate["candidate_id"]}|{role}', 32)
                    result['occurrence_id'] = occurrence
                    result['entity_id'] = occurrence  # Reviewed sharing is centralized below.
                    candidate_aliases = payload['claims'][claim_key].get(role + '_candidates', list(payload['terms']))
                    result['candidate_iris'] = [term_iris[a] for a in candidate_aliases if a in term_iris]
                    if inventory:
                        result['candidate_terms'] = [payload['terms'][a] for a in candidate_aliases]
                        if source := payload['claims'][claim_key].get(role + '_cultivar_source'):
                            result['cultivar_source'] = source
                        if source := payload['claims'][claim_key].get(role + '_treatment_source'):
                            result['treatment_source'] = source
                        if iri:
                            context_ids = payload['claims'][claim_key].get(role + '_definition_context_ids', [])
                            context = ' '.join(str(payload.get('definition_contexts', {}).get(k, {}).get('text', '')) for k in context_ids)
                            proposed = {key: result[key] for key in ('mapping', 'iri', 'label', 'reason')}
                            inventory.admit(payload['claims'][claim_key], role, result, concept, context)
                            if proposed['mapping'] != result['mapping']:
                                result['model_proposal'] = proposed
                            if result.get('iri'):
                                result['retrieved_term'] = concept
                                result['verified_ancestor_iris'] = inventory.ancestors(catalog, iri)
                    locked = locked_bindings.get((candidate['candidate_id'], role)) if registry_enabled else None
                    if locked and locked.get('iri'):
                        reused = deepcopy(locked)
                        reused.pop('_registry_entry_kind', None)
                        reused['occurrence_id'] = occurrence
                        reused['entity_id'] = occurrence
                        reused['candidate_iris'] = [term_iris[a] for a in candidate_aliases if a in term_iris] or [reused['iri']]
                        reused['candidate_terms'] = (
                            [payload['terms'][a] for a in candidate_aliases]
                            if (inventory and candidate_aliases) else reused['candidate_terms']
                        )
                        result = reused
                if inventory and role == 'relation':
                    relation_candidates = payload['claims'][claim_key]['relation_candidates']
                    result['candidate_iris'] = [relation_iris[a] for a in relation_candidates]
                    result['candidate_terms'] = [
                        {'iri': relation_iris[a], 'label': payload['relations'][a]['label'],
                         'definition': payload['relations'][a].get('definition', '')}
                        for a in relation_candidates
                    ]
                if inventory and role == 'relation' and iri:
                    issue = inventory.relation_issue(catalog, candidate, bindings, iri, result['mapping'])
                    if issue:
                        result['model_proposal'] = {key: result[key] for key in ('mapping', 'iri', 'label', 'reason')}
                        result.update(mapping='unresolved', iri=None, label=None, canonical_iri=None, admission_reason=issue)
                bindings[role] = result
            if entity_packet:
                bindings['relation'] = _build_fixed_relation_binding(catalog, candidate, bindings, inventory)
            output_protocol = (
                row_protocol.ENTITY_VERSION if (wire_format == 'tsv' and entity_packet)
                else (row_protocol.VERSION if wire_format == 'tsv'
                      else ('entity-grounding-json-v1' if entity_packet else 'grounding-json-v1'))
            )
            record = {'candidate_id': candidate['candidate_id'], 'document_key': document_key,
                'claim_signature': claim_signature(candidate), 'config_signature': config,
                'group_signature': signatures[candidate['candidate_id']], 'grouping_policy': GROUPING_POLICY,
                'group_size_limit': batch_size,
                'input_signature': stable_hash(user, 64),
                'extraction_warnings': extraction_warnings(candidate),
                'catalog_signature': catalog.signature, 'scope_id': catalog.profile['id'],
                'created_at': utc_now(), 'scope': selection['scope'], 'scope_reason': selection['scope_reason'],
                'abbreviation_definitions': payload['claims'][claim_key].get('abbreviation_definitions', []),
                'source_definition_context': deepcopy(source_definitions.get(candidate['candidate_id'], {})),
                'definition_context_policy': DEFINITION_CONTEXT_POLICY if include_definitions else 'disabled',
                'definition_context_signature': definitions_signature,
                'definition_file_sha256': source_file_hash,
                'bindings': bindings, 'original_claim': deepcopy(candidate),
                'mapping_review': 'model_proposed', 'scientific_validation': 'not_assessed',
                'policy': grounding_policy, 'model': actual_model, 'thinking': thinking,
                'classification_policy': CLASSIFICATION_POLICY,
                'annotation_policy': ANNOTATION_POLICY, 'property_usage_policy': USAGE_POLICY,
                'annotation_projection_policy': ANNOTATION_PROJECTION_POLICY,
                'property_type_policy': PROPERTY_TYPE_POLICY,
                'class_selection_policy': selection_policy, 'inventory_signature': inventory.signature if inventory else None,
                'model_provenance': 'request_metrics' if metrics else 'configured_client',
                'provider_request_id': metrics.get('provider_request_id'),
                'response_artifact': metrics.get('response_artifact'),
                'response_format': metrics.get('response_format'),
                'output_protocol': output_protocol,
                'resolved_model': metrics.get('resolved_model')}
            if registry_enabled:
                record['canonical_registry_version'] = CANONICAL_REGISTRY_VERSION
            for role in ('subject', 'object'):
                components = bindings[role].get('components') or {}
                if components.get('status') == 'held_bundled_organs':
                    record['extraction_warnings'].append({'code': 'possible_bundled_outcomes', 'role': role,
                        'message': components['summary'], 'source_text': candidate.get('source_evidence_span', '')})
            if candidate.get('measured_comparison'):
                from backend.domain.measured_comparison import assess_observation
                assess_observation(record, inventory)
            previous = old.get(candidate['candidate_id'])
            if previous and previous.get('claim_signature') == record['claim_signature']:
                if previous.get('extraction_review'):
                    record['extraction_review'] = deepcopy(previous['extraction_review'])
                    record['review_history'] = deepcopy(previous.get('review_history', []))
            refresh_eligibility(record, catalog)
            if registry_enabled:
                _record_clean_findings(record)
            records.append(record)
        return flag_consistency(records)

    def publish(records):
        for record in records:
            completed_rows[record['candidate_id']] = record
        # Only current completed inputs participate. Old pending rows remain
        # archived on disk without contaminating the current comparison.
        for record in flag_consistency(list(completed_rows.values())):
            persisted[record['candidate_id']] = record
        save_rows(path, list(persisted.values()))

    if not registry_enabled:
        batches = [[c for c in group if c['candidate_id'] in pending_ids] for group in groups]
        batches = [batch for batch in batches if batch]
        run_packets(packets(), assess, publish, workers, recover=recover)
    else:
        remaining = [c for c in valid if c['candidate_id'] in pending_ids]
        wave_num = 0
        while remaining:
            check_cancelled()
            wave_num += 1
            reused_records = []
            need_llm = []
            for cand in remaining:
                cid = cand['candidate_id']
                subj_hit = _try_registry_binding(
                    cand, 'subject', document_key=output.name, registry=canonical_reg,
                    catalog=catalog, inventory=inventory, glossary=glossary,
                    source_definitions=source_definitions, cultivars=cultivars,
                    default_paper_domain=doc_domain,
                )
                obj_hit = _try_registry_binding(
                    cand, 'object', document_key=output.name, registry=canonical_reg,
                    catalog=catalog, inventory=inventory, glossary=glossary,
                    source_definitions=source_definitions, cultivars=cultivars,
                    default_paper_domain=doc_domain,
                )
                if subj_hit and obj_hit and not cand.get('measured_comparison'):
                    rel_binding = _build_fixed_relation_binding(
                        catalog, cand, {'subject': subj_hit, 'object': obj_hit}, inventory,
                    )
                    if not rel_binding.get('under_review'):
                        if enrich_entities:
                            cand_dom = normalize_paper_domain(cand.get('paper_domain')) or doc_domain
                            cand_exp = expand_claim_names(cand, glossary)
                            _ensure_entity_card(cand_dom, cand_exp['subject'], subj_hit)
                            _ensure_entity_card(cand_dom, cand_exp['object'], obj_hit)
                        _sync_skos_hidden_for_reused(cand, subj_hit, 'subject')
                        _sync_skos_hidden_for_reused(cand, obj_hit, 'object')
                        rec = _build_registry_only_record(cand, subj_hit, obj_hit, rel_binding)
                        reused_records.append(rec)
                        reused_claim_count += 1
                        continue
                need_llm.append((cand, subj_hit, obj_hit))

            if reused_records:
                canonical_reg.save()
                publish(flag_consistency(reused_records))
                emit('info', f'Entity registry reused canonical bindings for {len(reused_records)} claim(s) without LLM calls')

            if not need_llm:
                break

            claimed_keys = set()
            wave_claims = []
            deferred_claims = []
            locked_bindings.clear()
            for cand, subj_hit, obj_hit in need_llm:
                unseen = []
                if not subj_hit:
                    unseen.append(_endpoint_key(cand, 'subject'))
                if not obj_hit:
                    unseen.append(_endpoint_key(cand, 'object'))
                if any(k in claimed_keys for k in unseen):
                    deferred_claims.append(cand)
                    continue
                claimed_keys.update(unseen)
                cand_dom = normalize_paper_domain(cand.get('paper_domain')) or doc_domain
                cand_exp = expand_claim_names(cand, glossary)
                if subj_hit:
                    if enrich_entities:
                        _ensure_entity_card(cand_dom, cand_exp['subject'], subj_hit)
                    _sync_skos_hidden_for_reused(cand, subj_hit, 'subject')
                    locked_bindings[(cand['candidate_id'], 'subject')] = subj_hit
                if obj_hit:
                    if enrich_entities:
                        _ensure_entity_card(cand_dom, cand_exp['object'], obj_hit)
                    _sync_skos_hidden_for_reused(cand, obj_hit, 'object')
                    locked_bindings[(cand['candidate_id'], 'object')] = obj_hit
                wave_claims.append(cand)

            if not wave_claims:
                # Defensive guard: always process at least one remaining claim.
                first_cand, _, _ = need_llm[0]
                wave_claims = [first_cand]
                deferred_claims = [c for c, _, _ in need_llm[1:]]

            if locked_bindings:
                canonical_reg.save()

            if enrich_entities:
                unseen_mentions = {}
                for cand in wave_claims:
                    exp = expand_claim_names(cand, glossary)
                    dom = normalize_paper_domain(cand.get('paper_domain')) or doc_domain
                    dom_key = dom or 'default'
                    for role in ('subject', 'object'):
                        if (cand['candidate_id'], role) in locked_bindings:
                            continue
                        raw_mention = exp[role]
                        norm_mention = normalize_entity_label(raw_mention)
                        if not norm_mention:
                            continue
                        card_key = (dom_key, norm_mention)
                        if card_key not in active_cards and card_key not in unseen_mentions:
                            unseen_mentions[card_key] = (dom, raw_mention)

                new_cards_saved = False
                for _card_key, (dom, raw_mention) in unseen_mentions.items():
                    check_cancelled()
                    _, saved_new = _ensure_entity_card(dom, raw_mention)
                    if saved_new:
                        new_cards_saved = True
                if new_cards_saved:
                    canonical_reg.save()

            wave_ids = {c['candidate_id'] for c in wave_claims}
            batches = [[c for c in group if c['candidate_id'] in wave_ids] for group in groups]
            batches = [batch for batch in batches if batch]
            llm_claim_count += len(wave_claims)
            emit('stage', f'Entity-first grounding wave {wave_num}: {len(wave_claims)} claim(s) via LLM, '
                 f'{len(deferred_claims)} queued for deduplicated reuse')
            run_packets(packets(), assess, publish, workers, recover=recover)
            remaining = deferred_claims

        reg_stats = canonical_reg.stats()
        if enrich_entities:
            emit('info', f'Guide Stage 2 enrichment: {enriched_count} newly profiled, '
                 f'{card_cache_count} card cache hit(s)')
        emit('info', f'Entity-first summary: {reused_claim_count} claim(s) reused from SKOS registry, '
             f'{llm_claim_count} grounded via LLM ({reg_stats["exact_entities"]} exact entities, '
             f'{reg_stats["broader_phrases"]} broader phrases in registry)')
    rows = [completed_rows[c['candidate_id']] for c in candidates if c['candidate_id'] in completed_rows]
    valid_ids = {c['candidate_id'] for c in candidates if not c.get('schema_error') and not c.get('superseded_by')}
    rows = [r for r in rows if r['candidate_id'] in valid_ids]
    rows = flag_consistency(rows)
    if preserve_unselected:
        persisted.update({row['candidate_id']: row for row in rows})
    save_rows(path, list(persisted.values()) if preserve_unselected else rows)
    return rows
