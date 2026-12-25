"""Version and provenance shared by production and offline readers."""
POLICY = 'scoped-index-hybrid-rrf-v10'
DATABASE = 'scoped_fts5.sqlite3'
FORMULAS = 'chebi_formulas.json'
HASHES = {
    DATABASE: '693e4e16a6f6d9f1b81f085930ae3c34427862bd56412420dda55895ef75cb91',
    FORMULAS: 'a7cec87b7018aaf710d20045a99b0a8f1b9f729453ca1c207827d6fd84ed0139',
}
SIGNATURE = ':'.join([POLICY, *HASHES.values()])
COMPATIBLE_SIGNATURES = frozenset({
    SIGNATURE,
    f'{POLICY}:dbdcc7c40b1ea31e0b5042c7a490f85456c3f65ebb885192c89dd40e4bc434e9:{HASHES[FORMULAS]}',
    f'{POLICY}:9151023c6dd47db321da028f9ce8b2d9b1b71c75514dab84ba66e8f59829612d:{HASHES[FORMULAS]}',
    f'{POLICY}:ef09c613b18a829fcf63cb1798ed86a1739396acb4cb7a41a73221f3a03a4951:{HASHES[FORMULAS]}',
})


def inventory_stale(row):
    # Legacy full-catalogue packets remain available to isolated evaluation callers.
    return (row.get('class_selection_policy') in {
                POLICY, 'scoped-index-hybrid-rrf-v9', 'scoped-index-hybrid-rrf-v8', 'scoped-index-hybrid-rrf-v7',
                'scoped-index-lexical-typed-shortlists-v6',
                'scoped-index-lexical-typed-shortlists-v5',
                'scoped-index-lexical-typed-shortlists-v4',
                'scoped-index-core-and-relation-shortlists-v3',
                'scoped-index-core-and-relation-shortlists-v2', 'scoped-formula-exact-bm25-v1'}
            or bool(row.get('inventory_signature'))) and row.get('inventory_signature') not in COMPATIBLE_SIGNATURES


def retrieved_class(binding):
    term = binding.get('retrieved_term') or {}
    return bool(term.get('kind') == 'class' and term.get('iri') == binding.get('iri')
                and term.get('inventory_signature') in COMPATIBLE_SIGNATURES)
