"""Classified coverage is independent of exact-predicate reasoning admission."""
from backend.domain.extraction_review import mapping_meaning_warnings, review_status
from backend.ontology.property_types import check_property_types
from backend.ontology.inventory_policy import retrieved_class
from backend.ontology.usage import direct_property_allowed

CLASSIFICATION_POLICY = 'ontology-classification-coverage-v6'


def binding_classified(binding, role, reference):
    if reference is None:
        return False
    allowed = reference.profile['allowed_object_properties' if role == 'relation' else 'allowed_classes']
    return bool(binding.get('mapping') in {'exact', 'broader'} and (binding.get('iri') in allowed or (role != 'relation' and retrieved_class(binding)))
                and (role != 'relation' or binding.get('mapping') != 'exact' or direct_property_allowed(binding.get('iri'))))


def row_mapping_warnings(row, reference):
    if hasattr(reference, 'terms'):
        return mapping_meaning_warnings(row, reference)
    return list(row.get('mapping_review_warnings') or [])


def warned_endpoint_roles(row, reference):
    return {w.get('role') for w in row_mapping_warnings(row, reference) if w.get('role') in ('subject', 'object')}


def endpoint_accepted(row, role, reference):
    return bool(binding_classified(row.get('bindings', {}).get(role, {}), role, reference)
                and role not in warned_endpoint_roles(row, reference))


def relation_property_type_status(row, reference):
    if hasattr(reference, 'terms'):
        return check_property_types(row, reference).get('status', 'not_applicable')
    return (row.get('property_type_check') or {}).get('status', 'not_applicable')


def relation_accepted(row, reference):
    rel_binding = row.get('bindings', {}).get('relation', {})
    if rel_binding.get('under_review'):
        return False
    warned_rel = any(w.get('role') == 'relation' for w in row_mapping_warnings(row, reference))
    return bool(not (row.get('original_claim') or {}).get('measured_comparison')
                and review_status(row) not in {'held', 'rejected'}
                and not warned_rel
                and not rel_binding.get('under_review')
                and binding_classified(rel_binding, 'relation', reference)
                and relation_property_type_status(row, reference) not in {'incompatible', 'missing_required_endpoint'})


def classification_complete(row, reference):
    return bool(not (row.get('original_claim') or {}).get('measured_comparison')
                and not any((b.get('components') or {}).get('grounding_completeness') in {'held', 'partial'} for b in row.get('bindings', {}).values())
                and row.get('scope') == 'in_scope' and review_status(row) not in {'held', 'rejected'}
                and not row.get('mapping_consistency_warnings')
                and not row_mapping_warnings(row, reference)
                and relation_accepted(row, reference)
                and all(endpoint_accepted(row, role, reference) for role in ('subject', 'object')))


def comparison_complete(row):
    return bool(row.get('scope') == 'in_scope' and row.get('comparison_assessment', {}).get('complete')
                and review_status(row) not in {'held', 'rejected'} and not row.get('mapping_consistency_warnings')
                and not row.get('mapping_review_warnings'))


def classification_counts(rows, reference):
    exact = 0
    broader = 0
    proposed_under_review = 0
    type_conflicts = 0
    missing_endpoint = 0
    type_reviews = 0
    endpoint_warns = 0
    mapping_warns = 0
    measured_comparisons = 0
    complete_measured_comparisons = 0
    classified_endpoint_mentions = 0
    classified_claims = 0
    classification_review_claims = 0
    for r in rows:
        scope = r.get('scope')
        rev_status = review_status(r)
        bindings = r.get('bindings', {})
        rel_binding = bindings.get('relation', {})
        warns = row_mapping_warnings(r, reference)
        warned_roles = {w.get('role') for w in warns if w.get('role') in ('subject', 'object')}
        warned_rel = any(w.get('role') == 'relation' for w in warns)
        ptype_status = relation_property_type_status(r, reference)
        rel_classified = binding_classified(rel_binding, 'relation', reference)
        is_measured = bool((r.get('original_claim') or {}).get('measured_comparison'))
        rel_ok = bool(
            not is_measured
            and rev_status not in {'held', 'rejected'}
            and not warned_rel
            and not rel_binding.get('under_review')
            and rel_classified
            and ptype_status not in {'incompatible', 'missing_required_endpoint'}
        )
        subj_ok = bool(binding_classified(bindings.get('subject', {}), 'subject', reference) and 'subject' not in warned_roles)
        obj_ok = bool(binding_classified(bindings.get('object', {}), 'object', reference) and 'object' not in warned_roles)
        comp_ok = bool(
            scope == 'in_scope'
            and r.get('comparison_assessment', {}).get('complete')
            and rev_status not in {'held', 'rejected'}
            and not r.get('mapping_consistency_warnings')
            and not r.get('mapping_review_warnings')
        )
        class_ok = bool(
            not is_measured
            and not any((b.get('components') or {}).get('grounding_completeness') in {'held', 'partial'} for b in bindings.values())
            and scope == 'in_scope'
            and rev_status not in {'held', 'rejected'}
            and not r.get('mapping_consistency_warnings')
            and not warns
            and rel_ok
            and subj_ok
            and obj_ok
        )
        if scope == 'in_scope':
            rel_mapping = rel_binding.get('mapping')
            if rel_ok:
                if rel_mapping == 'exact':
                    exact += 1
                elif rel_mapping == 'broader':
                    broader += 1
            elif rel_classified:
                proposed_under_review += 1
            if ptype_status == 'incompatible':
                type_conflicts += 1
            elif ptype_status == 'missing_required_endpoint':
                missing_endpoint += 1
            elif ptype_status == 'insufficient_type_info':
                type_reviews += 1
            endpoint_warns += len(warned_roles)
            if warns:
                mapping_warns += 1
            if r.get('comparison_assessment'):
                measured_comparisons += 1
            if comp_ok:
                complete_measured_comparisons += 1
            classified_endpoint_mentions += int(subj_ok) + int(obj_ok)
        if class_ok:
            classified_claims += 1
        if scope != 'out_of_scope' and rev_status != 'rejected' and not class_ok and not comp_ok:
            classification_review_claims += 1
    return {
        'measured_comparisons': measured_comparisons,
        'complete_measured_comparisons': complete_measured_comparisons,
        'classified_endpoint_mentions': classified_endpoint_mentions,
        'endpoint_review_warning_mentions': endpoint_warns,
        'mapping_review_warning_claims': mapping_warns,
        'classified_relation_mentions': exact + broader,
        'exact_relation_mentions': exact,
        'broader_relation_mentions': broader,
        'proposed_relation_under_review_mentions': proposed_under_review,
        'property_type_conflict_claims': type_conflicts,
        'property_type_missing_endpoint_claims': missing_endpoint,
        'property_type_review_claims': type_reviews,
        'classified_claims': classified_claims,
        'classification_review_claims': classification_review_claims,
    }
