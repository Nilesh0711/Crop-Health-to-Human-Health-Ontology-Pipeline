"""Domain-scoped routing and closed established-ontology subsets for the Indian potato journey."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from backend.config.paths import PDF_DIR

PAPER_DOMAIN_IDS = (
    'indian_soil_agronomy',
    'potato_composition_processing',
    'potato_human_health',
)

CROP_ONTOLOGY_SOURCES: tuple[str, ...] = (
    'co_320.owl',
    'co_321.owl',
    'co_324.owl',
    'co_327.owl',
    'co_330.owl',
    'co_334.owl',
    'co_338.owl',
    'co_341.owl',
    'co_357.owl',
)

EXTENSION_ONTOLOGY_SOURCES: tuple[str, ...] = (
    'indian_food_agro_ext.ttl',
    'transformon.owl',
    'agrovoc.nt',
)

CORE_ACTIVE_ONTOLOGY_SOURCES: frozenset[str] = frozenset({
    'agro.owl',
    'envo.owl',
    'peco.owl',
    'to.owl',
    'po.owl',
    'foodon.owl',
    'cdno.owl',
    'ons.owl',
    'chebi.owl.gz',
    'cmo.owl',
    'mondo.owl',
    'bfo_2020.owl',
    'ro.owl',
    *CROP_ONTOLOGY_SOURCES,
    *EXTENSION_ONTOLOGY_SOURCES,
})

DROPPED_ONTOLOGY_SOURCES: frozenset[str] = frozenset({
    'pato.owl',
    'ncbitaxon.owl.gz',
    'oba.owl',
    'hp.owl',
    'go.owl',
    'ecto.owl',
    'uo.owl',
})

PAPER_DOMAINS: dict[str, dict[str, Any]] = {
    'indian_soil_agronomy': {
        'id': 'indian_soil_agronomy',
        'label': 'Indian Soil & Crop Agronomy',
        'description': (
            'Soil properties, organic/mineral fertilizers, biochar, manure, tillage, crop residues, microbial inoculants (PSB/PGPR), '
            'agronomic biofortification, and crop growth, nutrient uptake, grain/tuber/seed composition, and yield across staple crops '
            '(potato, rice, wheat, pearl/finger/kodo/foxtail/barnyard/little millet, sorghum, chickpea, lentil, mung bean, black gram, pigeon pea, soybean, Indian mustard, turmeric, fenugreek).'
        ),
        'allowed_sources': CORE_ACTIVE_ONTOLOGY_SOURCES,
        'excluded_sources': DROPPED_ONTOLOGY_SOURCES,
    },
    'potato_composition_processing': {
        'id': 'potato_composition_processing',
        'label': 'Food Composition & Processing',
        'description': (
            'Nutritional, bioactive, and antinutrient composition and cooking/processing (boiling, parboiling, soaking, germination, '
            'milling, roasting, fermentation, cooling) across staple foods (potato, rice, wheat, millets, sorghum, pulses/dal/lentil/chickpea/mung/black gram/pigeon pea), '
            'spices (turmeric, fenugreek, black pepper, ginger, garlic), and traditional dishes (idli, dosa, dahi, curd, buttermilk, chapati, roti, khichdi, pakhoi, chyawanprash).'
        ),
        'allowed_sources': CORE_ACTIVE_ONTOLOGY_SOURCES,
        'excluded_sources': DROPPED_ONTOLOGY_SOURCES,
    },
    'potato_human_health': {
        'id': 'potato_human_health',
        'label': 'Indian Diet & Human Health',
        'description': (
            'Food-anchored human health outcomes, clinical/dietary intake studies, traditional diets, fermented foods, '
            'spices, and glycemic/cardiometabolic/renal/anemia/gut effects tied to staple foods (potato, rice, wheat/chapati, millets, sorghum, pulses/dal, turmeric/curcumin, fenugreek, black pepper/piperine, dahi/idli/dosa).'
        ),
        'allowed_sources': CORE_ACTIVE_ONTOLOGY_SOURCES,
        'excluded_sources': DROPPED_ONTOLOGY_SOURCES,
    },
}

_DOMAIN_PATTERNS: dict[str, tuple[tuple[re.Pattern[str], int], ...]] = {
    'indian_soil_agronomy': (
        (re.compile(r'\b(?:indo-gangetic|indian\s+soil|kufri|icar-cpri|alluvial|alfisol|vertisol|rhizosphere|soil\s+pH|available\s+phosphorus)\b', re.I), 4),
        (re.compile(r'\b(?:psb|pgpr|phosphate-solubilizing|biofertilizer|fertilizer|biochar|farmyard\s+manure|mulching|tillage|crop\s+residue|tuberization|urea|npk)\b', re.I), 3),
        (re.compile(r'\b(?:soil|root\s+architecture|root\s+length|plant\s+growth-promoting|solanum\s+tuberosum|pearl\s+millet|kodo\s+millet|rice-wheat|mustard)\b', re.I), 2),
    ),
    'potato_composition_processing': (
        (re.compile(r'\b(?:leaching|boiling|baking|frying|cooking|fermentation|germination|household\s+cooking|mineral\s+retention|thermal\s+processing|bioaccessibility)\b', re.I), 4),
        (re.compile(r'\b(?:anthocyanin|phytate|curcumin|fenugreek|idli|dosa|pakhoi|chyawanprash|dal|lentil|chickpea|millet|tuber\s+composition|nutrient\s+retention)\b', re.I), 3),
        (re.compile(r'\b(?:peeling|soaking|blanching|processing|composition|antinutrient|polyphenol)\b', re.I), 2),
    ),
    'potato_human_health': (
        (re.compile(r'\b(?:human\s+health|clinical\s+trial|nhanes|chronic\s+kidney\s+disease|glycemic|insulin|cardiovascular|cardiometabolic|resistant\s+starch)\b', re.I), 4),
        (re.compile(r'\b(?:dietary\s+intake|vegetarian\s+diet|indian\s+diet|food\s+habits|anemia|hemoglobin|hypertension|obesity|gut\s+microbiota|type\s+2\s+diabetes)\b', re.I), 3),
        (re.compile(r'\b(?:patients|adolescents|adults|human\s+diet|consumption|pregnant\s+women)\b', re.I), 2),
    ),
}


def normalize_paper_domain(value: str | None) -> str | None:
    """Normalize an optional paper domain identifier; 'auto' and None map to None."""
    if value is None:
        return None
    cleaned = str(value).strip().casefold()
    if not cleaned or cleaned == 'auto':
        return None
    if cleaned not in PAPER_DOMAINS:
        raise ValueError(f"Unsupported paper_domain '{value}'. Choose from: auto, {', '.join(PAPER_DOMAIN_IDS)}")
    return cleaned


def manifest_paper_domain(pdf_path: Path | str, *, manifest_path: Path | None = None) -> str | None:
    """Look up a PDF's curated domain in pdf/corpus_manifest.json if present."""
    manifest_file = manifest_path or (PDF_DIR / 'corpus_manifest.json')
    if not manifest_file.is_file():
        return None
    try:
        payload = json.loads(manifest_file.read_text(encoding='utf-8'))
    except Exception:
        return None
    target_name = Path(pdf_path).name
    for entry in payload.get('papers') or ():
        if isinstance(entry, dict) and entry.get('file') == target_name:
            return normalize_paper_domain(entry.get('domain'))
    return None


def detect_paper_domain(
    pdf_path: Path | str,
    *,
    title: str = '',
    text_sample: str = '',
    requested_domain: str | None = None,
    manifest_path: Path | None = None,
) -> tuple[str, str]:
    """Resolve paper domain via explicit choice -> corpus_manifest.json -> keyword scoring."""
    explicit = normalize_paper_domain(requested_domain)
    if explicit is not None:
        return explicit, 'user_selected'

    manifest_hit = manifest_paper_domain(pdf_path, manifest_path=manifest_path)
    if manifest_hit is not None:
        return manifest_hit, 'corpus_manifest'

    haystack = ' '.join((Path(pdf_path).stem.replace('_', ' '), str(title or ''), str(text_sample or '')[:4000]))
    scores: dict[str, int] = {}
    for domain_id in PAPER_DOMAIN_IDS:
        score = 0
        for pattern, weight in _DOMAIN_PATTERNS[domain_id]:
            score += weight * len(pattern.findall(haystack))
        scores[domain_id] = score

    best_domain = max(PAPER_DOMAIN_IDS, key=lambda d: (scores[d], -PAPER_DOMAIN_IDS.index(d)))
    if scores[best_domain] == 0:
        return 'indian_soil_agronomy', 'default_fallback'
    return best_domain, f'keyword_score:{scores}'


def allowed_ontology_sources(domain_id: str | None) -> frozenset[str] | None:
    """Return the narrowed established-ontology module set for a paper domain."""
    normalized = normalize_paper_domain(domain_id)
    if normalized is None:
        return None
    return PAPER_DOMAINS[normalized]['allowed_sources']


def active_core_ontology_sources() -> frozenset[str]:
    """Return the union of allowed ontology modules across all active domains."""
    return frozenset().union(*(spec['allowed_sources'] for spec in PAPER_DOMAINS.values()))


DOMAIN_ONTOLOGY_PRIORITY: dict[str, tuple[str, ...]] = {
    'indian_soil_agronomy': (
        'agro.owl', 'peco.owl', 'envo.owl', 'to.owl', 'po.owl', 'chebi.owl.gz',
        'foodon.owl', 'cdno.owl', 'ons.owl', 'cmo.owl', 'mondo.owl',
        'indian_food_agro_ext.ttl', 'transformon.owl', *CROP_ONTOLOGY_SOURCES, 'agrovoc.nt',
    ),
    'potato_composition_processing': (
        'foodon.owl', 'cdno.owl', 'ons.owl', 'to.owl', 'po.owl', 'chebi.owl.gz',
        'agro.owl', 'envo.owl', 'peco.owl', 'cmo.owl', 'mondo.owl',
        'indian_food_agro_ext.ttl', 'transformon.owl', *CROP_ONTOLOGY_SOURCES, 'agrovoc.nt',
    ),
    'potato_human_health': (
        'foodon.owl', 'cdno.owl', 'ons.owl', 'cmo.owl', 'mondo.owl', 'chebi.owl.gz',
        'to.owl', 'po.owl', 'peco.owl', 'agro.owl', 'envo.owl',
        'indian_food_agro_ext.ttl', 'transformon.owl', *CROP_ONTOLOGY_SOURCES, 'agrovoc.nt',
    ),
}


def domain_ontology_priority(domain_id: str | None) -> tuple[str, ...]:
    """Return canonical ontology source priority for deterministic tie-breaking."""
    normalized = normalize_paper_domain(domain_id)
    if normalized is None:
        return ()
    return DOMAIN_ONTOLOGY_PRIORITY.get(normalized, ())


def domain_metadata(domain_id: str | None) -> dict[str, Any] | None:
    """Return display metadata and active ontology list for a resolved domain."""
    normalized = normalize_paper_domain(domain_id)
    if normalized is None:
        return None
    spec = PAPER_DOMAINS[normalized]
    return {
        'id': spec['id'],
        'label': spec['label'],
        'description': spec['description'],
        'allowed_sources': sorted(spec['allowed_sources']),
    }


_GROUNDING_SCOPE_PROFILES: dict[str, dict[str, str]] = {
    'indian_soil_agronomy': {
        'id': 'indian_soil_agronomy',
        'crop': (
            'Staple food crops relevant to Indian agriculture (potato, rice, wheat, pearl/finger/kodo/foxtail/barnyard/little millet, '
            'sorghum, chickpea, lentil, mung bean, black gram, pigeon pea, soybean, Indian mustard, turmeric, fenugreek)'
        ),
        'research_question': (
            'How do soil conditions, organic manures, biochar, tillage, crop residues, mineral/foliar fertilizers (NPK, Zn, Fe, S), '
            'agronomic biofortification, and microbial inoculants (PSB/PGPR/Rhizobium) affect soil fertility, crop growth, '
            'nutrient uptake, grain/tuber/seed nutrient or antinutrient composition, and yield?'
        ),
        'scope_description': (
            'In scope (regardless of study country or geographic region): soil chemistry/fertility (available phosphorus, nitrogen, '
            'potassium, zinc, iron, sulphur, soil organic carbon, pH, enzymes, soil health, rhizosphere microbes), agronomic and '
            'biofortification practices (biochar, farmyard manure, compost, tillage, crop residue, irrigation, NPK/Zn/Fe/foliar '
            'fertilization, biofertilizers/PSB/PGPR/Rhizobium/endophytes), and crop growth, nutrient uptake, grain/tuber/seed '
            'nutrient or antinutrient composition (iron, zinc, protein, starch, vitamin C, phytic acid, curcumin), and yield for '
            'any in-scope crop (potato, rice, wheat, pearl/finger/kodo/foxtail/barnyard/little millet, sorghum, chickpea, lentil, '
            'mung bean, black gram, pigeon pea, soybean, Indian mustard, turmeric, fenugreek). Do NOT mark a valid agronomic or '
            'biofortification claim out_of_scope merely because the field, greenhouse, or pot study was conducted outside India.'
        ),
    },
    'potato_composition_processing': {
        'id': 'potato_composition_processing',
        'crop': (
            'Staple foods (potato, rice, wheat, millets, sorghum, pulses/lentil/chickpea/mung/black gram/pigeon pea), '
            'culinary spices (turmeric, fenugreek, black pepper, ginger, garlic), and traditional dishes/fermented foods'
        ),
        'research_question': (
            'What nutrients, bioactives, and antinutrients are present in staple foods, spices, and traditional dishes, and how do '
            'cooking, soaking, boiling, parboiling, leaching, milling, roasting, germination, cooling, and fermentation alter '
            'composition, digestibility, glycemic index, and mineral bioaccessibility?'
        ),
        'scope_description': (
            'In scope (regardless of study country or geographic region): nutritional/bioactive composition and antinutrients '
            '(iron, zinc, calcium, phosphorus, potassium, phytate/phytic acid, tannins, protein, starch, resistant starch, '
            'glycemic index, anthocyanins, curcumin, phenolics, polyphenols, vitamin C, dietary fiber) in in-scope staples '
            '(potato, rice, wheat, chapati/roti/bread, pearl/finger/kodo/foxtail/barnyard/little millet, sorghum, pulses/dal/'
            'lentil/chickpea/mung bean/black gram/pigeon pea), spices (turmeric, fenugreek, black pepper, ginger, garlic), and '
            'fermented/traditional foods (idli, dosa, dahi, curd, buttermilk, sourdough, khichdi, pakhoi, chyawanprash), and how '
            'cooking or processing alters retention, digestibility, or bioaccessibility. Do NOT reject valid food-composition or '
            'processing claims merely because the study was conducted outside India.'
        ),
    },
    'potato_human_health': {
        'id': 'potato_human_health',
        'crop': (
            'Staple foods (potato, rice, wheat/chapati, millets, sorghum, pulses/dal/lentil/chickpea/mung/black gram/pigeon pea), '
            'fermented foods (dahi, curd, idli, dosa, buttermilk), spices (turmeric/curcumin, fenugreek, black pepper/piperine, ginger, garlic), and Indian/plant-rich diets'
        ),
        'research_question': (
            'How do staple foods, traditional fermented dishes, culinary spices, and dietary patterns affect human dietary intake, '
            'physiological biomarkers, gut microbiota, and human health outcomes?'
        ),
        'scope_description': (
            'In scope (regardless of study country or cohort nationality): food-anchored nutrient composition and intake '
            'contributions (vitamin C, potassium, dietary fiber, iron, zinc, phosphorus, resistant starch, curcumin, piperine, '
            'polyphenols) and human health or biomarker outcomes (type 2 diabetes, glycemic/insulin response, HbA1c, insulin '
            'resistance/sensitivity, anemia/hemoglobin, blood pressure/hypertension, lipid profile/cholesterol, cardiovascular or '
            'cardiometabolic risk, liver/metabolic health, obesity/weight, chronic kidney disease, gut microbiota/digestion, '
            'inflammation) tied to potato, rice, wheat/chapati/bread, millets, sorghum, pulses/dal/lentil/chickpea/mung bean/'
            'black gram/pigeon pea, turmeric/curcumin, fenugreek, black pepper/piperine, ginger, garlic, fermented foods '
            '(dahi/curd/idli/dosa/buttermilk/fermented cereals or legumes), or Indian/vegetarian dietary patterns. Do NOT mark '
            'valid clinical or nutritional claims out_of_scope merely because the human cohort or trial was outside India.'
        ),
    },
}


def grounding_scope_profile(domain_id: str | None) -> dict[str, str] | None:
    """Return the grounding application_scope profile dict for an active Indian potato domain."""
    normalized = normalize_paper_domain(domain_id)
    if normalized is None:
        return None
    return dict(_GROUNDING_SCOPE_PROFILES[normalized])


PAPER_DOMAIN_CLASSIFICATION_SCHEMA: dict[str, Any] = {
    'type': 'object',
    'additionalProperties': False,
    'properties': {
        'paper_domain': {
            'type': 'string',
            'enum': list(PAPER_DOMAIN_IDS),
            'description': 'Primary research domain controlling extraction prompts and ontology grounding scope.',
        },
        'confidence': {
            'type': 'string',
            'enum': ['high', 'medium', 'low'],
            'description': 'Classifier confidence in the selected paper domain.',
        },
        'rationale': {
            'type': 'string',
            'minLength': 5,
            'description': 'One concise sentence explaining why this domain best fits the paper.',
        },
    },
    'required': ['paper_domain', 'confidence', 'rationale'],
}

_DOMAIN_CLASSIFICATION_SYSTEM = '''
You classify a scientific PDF into exactly one primary domain for our Indian Soil -> Indian Food & Cooking -> Human Health knowledge graph pipeline.

Choose strictly from these three domains:
1. `indian_soil_agronomy`:
   Indian soil chemistry & fertility (available phosphorus, nitrogen, potassium, organic carbon, pH, enzymes), biochar, farmyard manure, crop residue, tillage, NPK fertilizers, microbial inoculants (PSB, PGPR, rhizobacteria), crop cultivation, nutrient uptake, or yield trials across Indian crops (potato, rice, millets, wheat, pulses, soybean, Indian mustard).
2. `potato_composition_processing`:
   Nutritional/bioactive/antinutrient composition profiling (minerals, iron, zinc, phytate, starch, resistant starch, anthocyanins, curcumin, phenolics), household cooking, soaking, boiling, leaching, germination, milling, or fermentation of Indian staple foods (potato, rice, millets, wheat, pulses/dal/lentil/chickpea), traditional dishes/beverages (idli, dosa, pakhoi, chyawanprash), and spices (turmeric, fenugreek).
3. `potato_human_health`:
   Human nutrition, dietary intake surveys, Indian vegetarian/traditional dietary patterns & food habits, human clinical/feeding trials, epidemiology, anemia/hemoglobin, glycemic/insulin, cardiometabolic, obesity, gut microbiota, or renal health outcomes tied to Indian foods, fermented foods, millets, pulses, or culinary spices.

Disambiguation rules:
- Field soil / fertilizer / rhizosphere microbial experiments belong in `indian_soil_agronomy`.
- Laboratory cooking, boiling, leaching, cultivar nutrient profiling, or snack formulation belongs in `potato_composition_processing`, even if the introduction cites clinical dietary guidelines as motivation.
- Dietary intake surveys, clinical trials, or human health outcome reviews belong in `potato_human_health`.

Return JSON only matching the schema with `paper_domain`, `confidence`, and `rationale`.'''.strip()


def classify_paper_domain_llm(
    client,
    pdf_path: Path | str,
    *,
    title: str = '',
    section_headings: list[str] | tuple[str, ...] = (),
    text_sample: str = '',
    requested_domain: str | None = None,
) -> tuple[str, str, str]:
    """Classify a PDF into one of the 3 curated domains using the configured LLM."""
    explicit = normalize_paper_domain(requested_domain)
    if explicit is not None:
        return explicit, 'user_selected', ''

    unique_headings = [
        str(h).strip() for h in dict.fromkeys(section_headings or ())
        if str(h).strip()
    ][:15]
    user_payload = json.dumps({
        'filename': Path(pdf_path).name,
        'title': str(title or '').strip(),
        'section_headings': unique_headings,
        'opening_text': str(text_sample or '')[:5000],
    }, ensure_ascii=False, indent=2)

    def _check(answer: dict[str, Any]) -> None:
        if not isinstance(answer, dict):
            raise ValueError('Domain classification response must be a JSON object')
        dom = normalize_paper_domain(answer.get('paper_domain'))
        if dom not in PAPER_DOMAINS:
            raise ValueError(f"Unsupported paper_domain in LLM response: {answer.get('paper_domain')!r}")
        conf = str(answer.get('confidence') or '').strip().casefold()
        if conf not in {'high', 'medium', 'low'}:
            raise ValueError(f"Unsupported confidence in LLM response: {answer.get('confidence')!r}")
        rationale = str(answer.get('rationale') or '').strip()
        if len(rationale) < 5:
            raise ValueError('Domain classification rationale must be a concise non-empty sentence')

    has_ctx = hasattr(client, 'set_request_context')
    if has_ctx:
        client.set_request_context({'stage': 'document_preparation', 'document': Path(pdf_path).name})
    try:
        result = client.chat_json(
            _DOMAIN_CLASSIFICATION_SYSTEM,
            user_payload,
            max_tokens=4096,
            answer_token_hint=256,
            json_schema=PAPER_DOMAIN_CLASSIFICATION_SCHEMA,
            request_label='paper_domain_classification',
            response_check=_check,
        )
    finally:
        if has_ctx:
            client.set_request_context(None)

    _check(result)
    domain = normalize_paper_domain(result['paper_domain'])
    assert domain in PAPER_DOMAINS
    confidence = str(result['confidence']).strip().casefold()
    rationale = ' '.join(str(result['rationale']).split())
    return domain, f'llm_classified:{confidence}', rationale
