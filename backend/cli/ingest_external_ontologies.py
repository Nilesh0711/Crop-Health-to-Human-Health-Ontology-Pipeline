"""Download, normalize, and idempotently ingest external ontologies into scoped_fts5.sqlite3.

Managed external sources:
  - transformon.owl          (INRAE TransformON CSV concept scheme)
  - agrovoc.nt               (FAO AGROVOC Core N-Triples English SKOS concepts)
  - co_320.owl..co_357.owl   (CGIAR Crop Ontologies for Rice, Wheat, Sorghum, Pearl Millet,
                              Lentil, Chickpea, Pigeonpea, Finger Millet)
  - indian_food_agro_ext.ttl (Local BFO-aligned Indian dishes/fermentation/agronomy extension)

Does NOT overwrite existing OBO IRIs (uses INSERT OR IGNORE on terms).
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
import io
import json
from pathlib import Path
import re
import sqlite3
import urllib.request
import zipfile

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import OWL, RDF, RDFS, SKOS

from backend.config.paths import BACKEND_DIR, PROJECT_ROOT
from backend.evaluation.ontology_lookup import search_keys
from backend.ontology.inventory_policy import DATABASE
from backend.shared.storage import file_hash

BFO_PROCESS = 'http://purl.obolibrary.org/obo/BFO_0000015'
BFO_QUALITY = 'http://purl.obolibrary.org/obo/BFO_0000019'
BFO_MATERIAL = 'http://purl.obolibrary.org/obo/BFO_0000040'
TO_PLANT_TRAIT = 'http://purl.obolibrary.org/obo/TO_0000387'
IAO_DEFINITION = URIRef('http://purl.obolibrary.org/obo/IAO_0000115')
OBO_EXACT_SYN = URIRef('http://www.geneontology.org/formats/oboInOwl#hasExactSynonym')
OBO_RELATED_SYN = URIRef('http://www.geneontology.org/formats/oboInOwl#hasRelatedSynonym')

EXTERNAL_DIR = BACKEND_DIR / 'resources' / 'ontologies' / 'external'
LOCAL_EXT_TTL = BACKEND_DIR / 'resources' / 'ontologies' / 'indian_food_agro_ext.ttl'
DEFAULT_DB = PROJECT_ROOT / 'analysis' / 'single_stage' / 'v4_pilot' / DATABASE

TRANSFORMON_BASE = 'https://forge.inrae.fr/PO2-Tools/TransformON/-/raw/main/'
TRANSFORMON_SCHEMES: list[tuple[str, str, str]] = [
    ('Process', 'Process_hierarchy.csv', BFO_PROCESS),
    ('Step', 'Step_hierarchy.csv', BFO_PROCESS),
    ('Method', 'Method_hierarchy.csv', BFO_PROCESS),
    ('Attribute', 'Attribute_hierarchy.csv', BFO_QUALITY),
    ('Scale', 'Scale_hierarchy.csv', BFO_QUALITY),
    ('Material', 'Material_hierarchy.csv', BFO_MATERIAL),
    ('Component', 'Component_hierarchy.csv', BFO_MATERIAL),
]

AGROVOC_URL = 'https://agrovoc.fao.org/latestAgrovoc/agrovoc_core.nt.zip'
AGROVOC_ZIP = 'agrovoc_core.nt.zip'

CROP_ONTOLOGY_URLS: dict[str, str] = {
    'co_320.owl': 'https://cropontology.org/ontology/CO_320/Rice/owl',
    'co_321.owl': 'https://cropontology.org/ontology/CO_321/Wheat/owl',
    'co_324.owl': 'https://cropontology.org/ontology/CO_324/Sorghum/owl',
    'co_327.owl': 'https://cropontology.org/ontology/CO_327/Pearl%20millet/owl',
    'co_334.owl': 'https://cropontology.org/ontology/CO_334/Lentil/owl',
    'co_338.owl': 'https://cropontology.org/ontology/CO_338/Chickpea/owl',
    'co_341.owl': 'https://cropontology.org/ontology/CO_341/Pigeonpea/owl',
    'co_357.owl': 'https://cropontology.org/ontology/CO_357/Finger%20millet/owl',
}

MANAGED_SOURCES: tuple[str, ...] = (
    'transformon.owl',
    'agrovoc.nt',
    'indian_food_agro_ext.ttl',
    *sorted(CROP_ONTOLOGY_URLS.keys()),
)

_NT_URI_OBJ_RE = re.compile(r'^<([^>]+)>\s+<([^>]+)>\s+<([^>]+)>\s*\.\s*$')
_NT_LIT_OBJ_RE = re.compile(
    r'^<([^>]+)>\s+<([^>]+)>\s+"((?:[^"\\]|\\.)*)"(?:@([a-zA-Z0-9-]+)|\^\^<[^>]+>)?\s*\.\s*$'
)
_UNICODE_ESC_RE = re.compile(r'\\u([0-9a-fA-F]{4})|\\U([0-9a-fA-F]{8})')

_AGROVOC_TOP_PROCESS = {
    'process', 'processes', 'activity', 'activities', 'method', 'methods',
    'technique', 'techniques', 'operation', 'operations', 'procedure', 'procedures',
    'management', 'treatment', 'processing', 'cultivation', 'cropping',
}
_AGROVOC_TOP_QUALITY = {
    'property', 'properties', 'feature', 'features', 'attribute', 'attributes',
    'trait', 'traits', 'quality', 'qualities', 'characteristic', 'characteristics',
    'state', 'states', 'index', 'ratio', 'yield', 'efficiency', 'availability',
}
_AGROVOC_TOP_MATERIAL = {
    'product', 'products', 'substance', 'substances', 'material', 'materials',
    'organism', 'organisms', 'food', 'foods', 'soil', 'soils', 'plant', 'plants',
    'chemical', 'chemicals', 'compound', 'compounds', 'fertilizer', 'fertilizers',
    'crop', 'crops', 'feed', 'feeds', 'beverage', 'beverages',
}


def _unescape_nt(raw: str) -> str:
    text = raw.replace('\\"', '"').replace('\\n', ' ').replace('\\r', ' ').replace('\\t', ' ').replace('\\\\', '\\')
    return _UNICODE_ESC_RE.sub(
        lambda m: chr(int(m.group(1) or m.group(2), 16)),
        text,
    ).strip()


def _download(url: str, dest: Path, *, force: bool = False) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and dest.stat().st_size > 0 and not force:
        return dest
    print(f'  Downloading {url} -> {dest.name} ...', flush=True)
    req = urllib.request.Request(url, headers={'User-Agent': 'indian-soil-crop-health-ontology-ingestor/1.0'})
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = resp.read()
    tmp = dest.with_suffix(dest.suffix + '.part')
    tmp.write_bytes(data)
    tmp.replace(dest)
    print(f'    saved {len(data) / 1048576:.2f} MB', flush=True)
    return dest


def _literal_en(graph: Graph, subject: URIRef, predicate: URIRef) -> str:
    vals = list(graph.objects(subject, predicate))
    en = [str(v).strip() for v in vals if isinstance(v, Literal) and (v.language in (None, 'en') or str(v.language).startswith('en-')) and str(v).strip()]
    if en:
        return en[0]
    other = [str(v).strip() for v in vals if isinstance(v, Literal) and str(v).strip()]
    return other[0] if other else ''


def _literals_en(graph: Graph, subject: URIRef, predicate: URIRef) -> list[str]:
    out = []
    for v in graph.objects(subject, predicate):
        if isinstance(v, Literal) and (v.language in (None, 'en') or str(v.language).startswith('en-')):
            text = str(v).strip()
            if text:
                out.append(text)
    return out


def _split_alt_labels(raw: str) -> list[str]:
    if not raw:
        return []
    parts = [p.strip() for p in re.split(r'[;|]', raw) if p.strip()]
    return parts


def parse_transformon(external_dir: Path, *, force: bool = False) -> list[tuple[dict, list[tuple[str, int]]]]:
    tfo_dir = external_dir / 'transformon'
    records: list[tuple[dict, list[tuple[str, int]]]] = []
    seen_iris: set[str] = set()

    for name, hier_file, bfo_upper in TRANSFORMON_SCHEMES:
        csv_path = _download(f'{TRANSFORMON_BASE}{name}.csv', tfo_dir / f'{name}.csv', force=force)
        hier_path = _download(f'{TRANSFORMON_BASE}{hier_file}', tfo_dir / hier_file, force=force)

        rows: list[dict[str, str]] = []
        label_to_iri: dict[str, str] = {}
        with csv_path.open('r', encoding='utf-8-sig', errors='replace', newline='') as fh:
            reader = csv.DictReader(fh, delimiter=';')
            for row in reader:
                uri = (row.get('uri') or '').strip()
                if not uri.startswith(('http://', 'https://')):
                    continue
                if (row.get('deprecated') or '').strip().casefold() in {'true', '1', 'yes'}:
                    continue
                label = (row.get('label@en') or '').strip()
                if not label:
                    continue
                rows.append(row)
                label_to_iri.setdefault(label.casefold(), uri)

        child_to_parents: dict[str, set[str]] = defaultdict(set)
        with hier_path.open('r', encoding='utf-8-sig', errors='replace', newline='') as fh:
            reader = csv.DictReader(fh, delimiter=';')
            for row in reader:
                father = (row.get('father') or '').strip().casefold()
                son = (row.get('son') or '').strip().casefold()
                f_iri = label_to_iri.get(father)
                s_iri = label_to_iri.get(son)
                if f_iri and s_iri and f_iri != s_iri:
                    child_to_parents[s_iri].add(f_iri)

        for row in rows:
            uri = (row.get('uri') or '').strip()
            if uri in seen_iris:
                continue
            seen_iris.add(uri)
            label = (row.get('label@en') or '').strip()
            alt_labels = _split_alt_labels(row.get('altLabel@en') or '')
            definition = ' '.join((row.get('description@en') or row.get('scopeNote') or '').split()).strip()
            parents = sorted(child_to_parents.get(uri, set()))
            if not parents:
                parents = [bfo_upper]
            exact_syns = sorted({s for s in alt_labels if s.casefold() != label.casefold()})
            info = {
                'iri': uri,
                'label': label,
                'definition': definition,
                'parents': parents,
                'kind': 'class',
                'exact_synonyms': exact_syns,
                'source': 'transformon.owl',
            }
            syn_pairs = [(label, 0)] + [(s, 1) for s in exact_syns]
            records.append((info, syn_pairs))

    return records


def parse_agrovoc(external_dir: Path, *, force: bool = False) -> list[tuple[dict, list[tuple[str, int]]]]:
    zip_path = _download(AGROVOC_URL, external_dir / AGROVOC_ZIP, force=force)
    agrovoc_prefix = 'http://aims.fao.org/aos/agrovoc/'

    rdf_type_concept = 'http://www.w3.org/2004/02/skos/core#Concept'
    p_type = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#type'
    p_value = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#value'
    p_pref = 'http://www.w3.org/2004/02/skos/core#prefLabel'
    p_alt = 'http://www.w3.org/2004/02/skos/core#altLabel'
    p_xl_pref = 'http://www.w3.org/2008/05/skos-xl#prefLabel'
    p_xl_alt = 'http://www.w3.org/2008/05/skos-xl#altLabel'
    p_xl_form = 'http://www.w3.org/2008/05/skos-xl#literalForm'
    p_def = 'http://www.w3.org/2004/02/skos/core#definition'
    p_scope = 'http://www.w3.org/2004/02/skos/core#scopeNote'
    p_broader = 'http://www.w3.org/2004/02/skos/core#broader'
    p_dep = 'http://www.w3.org/2002/07/owl#deprecated'

    concepts: set[str] = set()
    deprecated: set[str] = set()
    pref_en: dict[str, str] = {}
    alt_en: dict[str, set[str]] = defaultdict(set)
    defs_en: dict[str, str] = {}
    broader: dict[str, set[str]] = defaultdict(set)
    xl_pref_links: dict[str, str] = {}
    xl_alt_links: dict[str, list[str]] = defaultdict(list)
    xl_forms_en: dict[str, str] = {}
    def_links: dict[str, list[str]] = defaultdict(list)
    xdef_values_en: dict[str, str] = {}

    with zipfile.ZipFile(zip_path, 'r') as zf:
        nt_names = [n for n in zf.namelist() if n.lower().endswith('.nt')]
        if not nt_names:
            raise ValueError(f'No .nt file found in {zip_path}: {zf.namelist()}')
        with zf.open(nt_names[0], 'r') as raw_stream:
            for raw_line in io.TextIOWrapper(raw_stream, encoding='utf-8', errors='replace'):
                line = raw_line.strip()
                if not line or not line.startswith(f'<{agrovoc_prefix}'):
                    continue
                m_uri = _NT_URI_OBJ_RE.match(line)
                if m_uri:
                    s, p, o = m_uri.groups()
                    if p == p_type and o == rdf_type_concept:
                        concepts.add(s)
                    elif p == p_broader and o.startswith(agrovoc_prefix):
                        broader[s].add(o)
                    elif p == p_xl_pref and o.startswith(agrovoc_prefix + 'xl_en_'):
                        xl_pref_links[s] = o
                    elif p == p_xl_alt and o.startswith(agrovoc_prefix + 'xl_en_'):
                        xl_alt_links[s].append(o)
                    elif p == p_def and o.startswith(agrovoc_prefix + 'xDef_'):
                        def_links[s].append(o)
                    continue
                m_lit = _NT_LIT_OBJ_RE.match(line)
                if m_lit:
                    s, p, val_raw, lang = m_lit.groups()
                    if p == p_dep and val_raw.casefold() in {'true', '1'}:
                        deprecated.add(s)
                        continue
                    is_en = bool(lang and (lang.casefold() == 'en' or lang.casefold().startswith('en-')))
                    if not is_en:
                        continue
                    if p == p_xl_form:
                        xl_forms_en[s] = _unescape_nt(val_raw)
                    elif p == p_value and s.startswith(agrovoc_prefix + 'xDef_'):
                        xdef_values_en[s] = _unescape_nt(val_raw)
                    elif p == p_pref:
                        pref_en.setdefault(s, _unescape_nt(val_raw))
                    elif p == p_alt:
                        cleaned = _unescape_nt(val_raw)
                        if cleaned:
                            alt_en[s].add(cleaned)
                    elif p == p_def:
                        cleaned = _unescape_nt(val_raw)
                        if cleaned:
                            defs_en[s] = cleaned
                    elif p == p_scope and s not in defs_en:
                        cleaned = _unescape_nt(val_raw)
                        if cleaned:
                            defs_en[s] = cleaned

    for s, xl_iri in xl_pref_links.items():
        if s not in pref_en and xl_iri in xl_forms_en:
            pref_en[s] = xl_forms_en[xl_iri]
    for s, xl_iris in xl_alt_links.items():
        for xl_iri in xl_iris:
            if xl_iri in xl_forms_en:
                alt_en[s].add(xl_forms_en[xl_iri])
    for s, xd_iris in def_links.items():
        if s not in defs_en:
            for xd_iri in xd_iris:
                if xd_iri in xdef_values_en:
                    defs_en[s] = xdef_values_en[xd_iri]
                    break

    active = [iri for iri in sorted(concepts) if iri not in deprecated and pref_en.get(iri)]
    active_set = set(active)

    bfo_cache: dict[str, str | None] = {}

    def infer_bfo(iri: str) -> str | None:
        if iri in bfo_cache:
            return bfo_cache[iri]
        frontier = [iri]
        visited = {iri}
        depth = 0
        while frontier and depth < 8:
            next_frontier = []
            for cur in frontier:
                lbl_words = set(re.findall(r'[a-z]+', pref_en.get(cur, '').casefold()))
                if cur in active_set:
                    if lbl_words & _AGROVOC_TOP_PROCESS and depth >= 1:
                        bfo_cache[iri] = BFO_PROCESS
                        return BFO_PROCESS
                    if lbl_words & _AGROVOC_TOP_QUALITY and depth >= 1:
                        bfo_cache[iri] = BFO_QUALITY
                        return BFO_QUALITY
                    if lbl_words & _AGROVOC_TOP_MATERIAL and depth >= 1:
                        bfo_cache[iri] = BFO_MATERIAL
                        return BFO_MATERIAL
                for par in broader.get(cur, ()):
                    if par not in visited:
                        visited.add(par)
                        next_frontier.append(par)
            frontier = next_frontier
            depth += 1
        bfo_cache[iri] = None
        return None

    records: list[tuple[dict, list[tuple[str, int]]]] = []
    for iri in active:
        label = pref_en[iri]
        exact_syns = sorted({s for s in alt_en.get(iri, ()) if s.casefold() != label.casefold()})
        parents = sorted(p for p in broader.get(iri, ()) if p in active_set and p != iri)
        if not parents:
            inferred = infer_bfo(iri)
            if inferred:
                parents = [inferred]
        info = {
            'iri': iri,
            'label': label,
            'definition': defs_en.get(iri, ''),
            'parents': parents,
            'kind': 'class',
            'exact_synonyms': exact_syns,
            'source': 'agrovoc.nt',
        }
        syn_pairs = [(label, 0)] + [(s, 1) for s in exact_syns]
        records.append((info, syn_pairs))

    return records


def parse_crop_ontology(source_name: str, url: str, external_dir: Path, *, force: bool = False) -> list[tuple[dict, list[tuple[str, int]]]]:
    path = _download(url, external_dir / 'crop_ontologies' / source_name, force=force)
    data = path.read_bytes()
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError(f'Refusing XML DTD/ENTITY in {source_name}')
    graph = Graph().parse(data=data, format='xml')

    records: list[tuple[dict, list[tuple[str, int]]]] = []
    seen: set[str] = set()
    for uri in graph.subjects(RDF.type, OWL.Class):
        if not isinstance(uri, URIRef):
            continue
        iri = str(uri)
        if not iri.startswith(('http://', 'https://')) or iri in seen:
            continue
        if any(str(v).casefold() in {'true', '1'} for v in graph.objects(uri, OWL.deprecated)):
            continue
        label = _literal_en(graph, uri, RDFS.label)
        if not label:
            continue
        seen.add(iri)
        definition = (
            _literal_en(graph, uri, IAO_DEFINITION)
            or _literal_en(graph, uri, SKOS.definition)
            or _literal_en(graph, uri, RDFS.comment)
        )
        exact_syns = sorted({
            s for s in (
                _literals_en(graph, uri, OBO_EXACT_SYN)
                + _literals_en(graph, uri, SKOS.altLabel)
            )
            if s.casefold() != label.casefold()
        })
        parents = sorted({
            str(p) for p in graph.objects(uri, RDFS.subClassOf)
            if isinstance(p, URIRef) and str(p).startswith(('http://', 'https://')) and str(p) != iri
        })
        if not parents:
            parents = [TO_PLANT_TRAIT, BFO_QUALITY]
        info = {
            'iri': iri,
            'label': label,
            'definition': ' '.join(definition.split()),
            'parents': parents,
            'kind': 'class',
            'exact_synonyms': exact_syns,
            'source': source_name,
        }
        syn_pairs = [(label, 0)] + [(s, 1) for s in exact_syns]
        records.append((info, syn_pairs))

    return records


def parse_local_ttl(ttl_path: Path) -> list[tuple[dict, list[tuple[str, int]]]]:
    graph = Graph().parse(str(ttl_path), format='turtle')
    source_name = ttl_path.name
    records: list[tuple[dict, list[tuple[str, int]]]] = []
    for uri in sorted(graph.subjects(RDF.type, OWL.Class), key=str):
        if not isinstance(uri, URIRef):
            continue
        iri = str(uri)
        label = _literal_en(graph, uri, RDFS.label)
        if not label:
            continue
        definition = _literal_en(graph, uri, IAO_DEFINITION)
        exact_syns = sorted({s for s in _literals_en(graph, uri, OBO_EXACT_SYN) if s.casefold() != label.casefold()})
        rel_syns = sorted({s for s in _literals_en(graph, uri, OBO_RELATED_SYN) if s.casefold() != label.casefold()})
        parents = sorted({
            str(p) for p in graph.objects(uri, RDFS.subClassOf)
            if isinstance(p, URIRef) and str(p).startswith(('http://', 'https://')) and str(p) != iri
        })
        info = {
            'iri': iri,
            'label': label,
            'definition': ' '.join(definition.split()),
            'parents': parents,
            'kind': 'class',
            'exact_synonyms': exact_syns,
            'source': source_name,
        }
        syn_pairs = [(label, 0)] + [(s, 1) for s in exact_syns] + [(s, 4) for s in rel_syns]
        records.append((info, syn_pairs))
    return records


def upsert_into_sqlite(db_path: Path, source_records: dict[str, list[tuple[dict, list[tuple[str, int]]]]]) -> dict[str, int]:
    conn = sqlite3.connect(str(db_path))
    inserted: dict[str, int] = {}
    try:
        conn.execute('BEGIN')
        placeholders = ','.join('?' for _ in MANAGED_SOURCES)
        managed_iris = [
            r[0] for r in conn.execute(
                f'SELECT iri FROM terms_fts WHERE source IN ({placeholders})',
                MANAGED_SOURCES,
            ).fetchall()
        ]
        if managed_iris:
            for start in range(0, len(managed_iris), 500):
                chunk = managed_iris[start:start + 500]
                ph = ','.join('?' for _ in chunk)
                conn.execute(f'DELETE FROM names WHERE iri IN ({ph})', chunk)
                conn.execute(f'DELETE FROM terms WHERE iri IN ({ph})', chunk)
            conn.execute(f'DELETE FROM terms_fts WHERE source IN ({placeholders})', MANAGED_SOURCES)

        term_rows = []
        fts_rows = []
        name_rows = []
        existing_iris = {r[0] for r in conn.execute('SELECT iri FROM terms').fetchall()}

        for source_name, recs in source_records.items():
            count = 0
            for info, syn_pairs in recs:
                iri = info['iri']
                if iri in existing_iris:
                    continue
                existing_iris.add(iri)
                info_json = json.dumps(info, ensure_ascii=False)
                term_rows.append((iri, 15, 0, info_json))
                fts_rows.append((
                    iri, source_name, 'class',
                    info.get('label') or '',
                    ' | '.join(info.get('exact_synonyms') or ()),
                    info.get('definition') or '',
                ))
                seen_keys: set[tuple[str, int]] = set()
                for text, weight in syn_pairs:
                    for key in search_keys(text):
                        pair = (key, weight)
                        if pair not in seen_keys:
                            seen_keys.add(pair)
                            name_rows.append((key, weight, iri))
                count += 1
            inserted[source_name] = count

        conn.executemany('INSERT OR IGNORE INTO terms VALUES(?, ?, ?, ?)', term_rows)
        conn.executemany('INSERT INTO terms_fts VALUES(?, ?, ?, ?, ?, ?)', fts_rows)
        for start in range(0, len(name_rows), 50000):
            conn.executemany('INSERT INTO names VALUES(?, ?, ?)', name_rows[start:start + 50000])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return inserted


def main() -> None:
    parser = argparse.ArgumentParser(description='Ingest TransformON, FAO AGROVOC, Crop Ontologies, and local Indian extension TTL into scoped_fts5.sqlite3.')
    parser.add_argument('--db', type=Path, default=DEFAULT_DB)
    parser.add_argument('--external-dir', type=Path, default=EXTERNAL_DIR)
    parser.add_argument('--local-ttl', type=Path, default=LOCAL_EXT_TTL)
    parser.add_argument('--force-download', action='store_true')
    args = parser.parse_args()

    source_records: dict[str, list[tuple[dict, list[tuple[str, int]]]]] = {}

    print('[1/4] Parsing local Indian extension TTL ...', flush=True)
    source_records[args.local_ttl.name] = parse_local_ttl(args.local_ttl)
    print(f"  {args.local_ttl.name}: {len(source_records[args.local_ttl.name])} classes", flush=True)

    print('[2/4] Fetching & parsing TransformON ...', flush=True)
    source_records['transformon.owl'] = parse_transformon(args.external_dir, force=args.force_download)
    print(f"  transformon.owl: {len(source_records['transformon.owl'])} classes", flush=True)

    print('[3/4] Fetching & parsing CGIAR Crop Ontologies ...', flush=True)
    for source_name, url in sorted(CROP_ONTOLOGY_URLS.items()):
        try:
            recs = parse_crop_ontology(source_name, url, args.external_dir, force=args.force_download)
            source_records[source_name] = recs
            print(f'  {source_name}: {len(recs)} classes', flush=True)
        except Exception as exc:
            print(f'  SKIP {source_name}: {exc}', flush=True)

    print('[4/4] Fetching & streaming FAO AGROVOC Core NT ...', flush=True)
    source_records['agrovoc.nt'] = parse_agrovoc(args.external_dir, force=args.force_download)
    print(f"  agrovoc.nt: {len(source_records['agrovoc.nt'])} classes", flush=True)

    print('Upserting into SQLite ...', flush=True)
    inserted = upsert_into_sqlite(args.db, source_records)
    total_added = sum(inserted.values())
    print(f'Inserted total: {total_added} classes')
    for src, cnt in inserted.items():
        print(f'  {src:28s}: {cnt:6d}')
    digest = file_hash(args.db)
    print(f'New SHA-256 ({args.db.name}): {digest}')


if __name__ == '__main__':
    main()
