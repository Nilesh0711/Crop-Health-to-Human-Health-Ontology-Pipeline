"""Domain-specific FKG.in-FCN extraction prompts for the 3-stage Indian potato journey."""

from __future__ import annotations

from backend.domain.paper_domains import PAPER_DOMAIN_IDS, normalize_paper_domain
from backend.stages.claim_extraction.contract import CLOSED_PREDICATE_SET_VERSION

DOMAIN_CLOSED_RELATION_CORE = f'''
# BOUNDED EXTRACTION ({CLOSED_PREDICATE_SET_VERSION})
Each claim is subject -> one approved object property (predicate_alias) -> object. Use the glossary's definitions and endpoint rules to check whether the cited clause directly asserts that property. Extract strictly within the active paper's domain—cross-domain links are joined later during grounding and reasoning. Omit unclear, hedged, or weakly supported claims; return {{"claims": []}} when no approved property fits.

## Ontology assertions
- Select P1-P12 ONLY when the cited clause supports the property, causal direction (put cause first), endpoint kinds, and certainty.
- Choose predicate alias using the general BFO distinction:
  - `P1`/`P2` (`positively/negatively regulates characteristic`): explicit **process or intervention** in `subject` increasing/decreasing a **measured trait, concentration, level, or biomarker** in `object`. `subject` MUST be a process phrase (never a static product like `formulation` or bare organism). When a static nutrient/compound directly influences a trait or disease without a process verb, use `P3` or `P10`.
  - `P11`/`P12` (`positively/negatively regulates`): BOTH `subject` and `object` are biological processes (never a measured trait or level).
  - `P10` (`causes or contributes to condition`): an explicit factor causes or contributes to a disease or abnormal condition (never neutral physiological levels or unestablished associations).
  - `P3` (`causally influences`): continuant-to-continuant or compound-to-trait causal link.
  - `P8` (`has input`): specific named food/ingredient as input to an ingestion/exposure process (never abstract `daily intake -> has input -> nutrient`).
  - `P5` (`correlated with`): two measured variables with stated sign/significance in `claim_effect`/`quantitative_value`; omit non-significant correlations.
  - `P6` (`produces`): actual biological production by the producer (not uptake, delivery, or accumulation).
- Reject passive non-reversed roles, undirected ANOVA significance summaries, parallel trends, and bare group comparisons (`Group A had 12% lower Trait Q than Group B`). Put situational conditions in `fcn_claim.claim_condition` unless causally active.

## Clean canonical endpoints & anchors
- Express `subject` and `object` as short, self-contained **core scientific noun phrases (1 to 3 words ideal)** so matching concepts connect across papers. Put the exact paper wording in `subject_anchor`, `object_anchor`, and `relation_anchor` (verbatim spans, no ellipses):
  - **Cultivars, colors, lines:** Put named varieties, flesh/skin colors, and mutant/breeding lines (`Kufri Pukhraj`, `purple-fleshed`, `edited line`) ONLY in `fcn_claim.cultivar_or_variety`—keep `subject`/`object` clean (`potato`).
  - **States, timing, doses, host food qualifiers:** Put cooking/processing states, physical forms, formulations, dosages, timing states (`postprandial`, `fasting`), and host food qualifiers (`in potato`, `in millet`) ONLY in `fcn_claim.claim_condition`.
  - **Nutrient traits & compounds:** Drop host prefixes on nutrient subjects (`resistant starch`, `anthocyanin`, `curcumin`) AND on nutrient concentration traits (`vitamin C concentration`, `ascorbic acid concentration`, `iron concentration`, `phytic acid concentration`—not `potato vitamin C content` or `millet iron content`). Keep crop specificity on agronomic plant traits (`potato tuber yield`).
  - **Clinical/nutrition & soil phrasing:** For `P5`/`P10`, keep food subjects clean (`potato`, `millet`, `lentil`, rather than `"X consumption"` / `"X intake"`), keep nutrient objects clean (`saturated fat`, `sugar`, `cholesterol`, rather than `"X intake"`), keep conditions clean (`hypertension`, `type 2 diabetes`, `anemia`, rather than `"X risk"`), and keep core biomarkers clean (`blood glucose level`, `blood insulin level` with `postprandial`/`fasting` in `claim_condition`). For soil treatments, use clean single base practices (`phosphorus application`, `potassium application`, `biochar application`, rather than bundled `"combined X and Y application"`).
- NEVER put verb/gerund change phrases (`increasing X`, `reduction in X`), vague umbrella nouns (`soil properties`, `soil physicochemical properties`, `growth parameters`, `antinutritional factors`), leading direction modifiers (`low iron bioavailability`, keeping clinical names like `low-density lipoprotein`), slash/`with`-bundled co-treatments (`retention/incorporation`, `conservation tillage with residue retention`—keep `conservation tillage` in `subject` and move `with residue retention` to `claim_condition`), lab/recipe filler (`deionized water`, `control sample`), infinitives (`to reach...`), comparatives, local codes (`F1`–`F5`, `T8`, `CM1`), generic product labels (`finished snack`, `baked snack`, `conventional binding agents`), unexpanded acronyms/element symbols (`N`, `P`, `K`), chemical formulas, inline numbers/units, or `and`-lists in `subject` or `object`.
- Split independent outcomes into separate atomic claims. Supply `subject`, `predicate_alias`, `object`, ascending unique `evidence_sentence_ids`, `subject_anchor`, `object_anchor`, `relation_anchor`, and `fcn_claim` (no `relation`, `qualifiers`, or `measured_comparison`).'''.strip()

FCN_CLAIM_GRAMMAR_INSTRUCTIONS = '''
# STREAMLINED FCN STRUCTURED CLAIM GRAMMAR (`fcn_claim` — 11 fields)
Populate these 11 high-signal fields (`""` when absent):
- `claim_normalized`: Lowercase `<subject> <verb_phrase>` statement without statistics, mechanisms, cultivars, or conditions (e.g., `potato contains dietary fiber`, `boiling reduces vitamin c concentration`).
- `claim_property`: Intrinsic composition or characteristic (e.g., `contains anthocyanins`, `contributes 10% of daily vitamin C intake`), or `""` for effect-only claims.
- `claim_effect`: Action, change, or outcome (e.g., `increases potato tuber yield`, `lowers blood glucose level`, `increased risk`), or `""` for composition-only claims.
- `claim_effect_type`: Dominant category (`agronomy`, `soil`, `processing`, `nutrition`, `metabolism`, `cardiovascular`, `renal`, `digestion`, `inflammation`, `weight`, `mental`, `health`), or `""`. Return `""` when `claim_effect` is empty.
- `claim_mechanism`: Stated pathway starting with `by`, `via`, or `through`, or `""`.
- `claim_condition`: Treatment state, physical form, timing (`postprandial`, `fasting`), host context (`in potato`, `from potato`), dose, or comparator (`compared with raw tubers`, `over respective control`), else `""`. NEVER put cultivars, bare quantifiers (`many`, `several`, `most`, `some`), or meta-study placeholders (`present study`, `in this study`, `reported value`) here.
- `cultivar_or_variety`: Named crop cultivar, landrace, flesh color, or accession, else `""`.
- `quantitative_value`: Explicit measurement, `%` change, `p`-value, or unit with dry/fresh weight basis, else `""`.
- `geographic_context`: Explicit location (`Punjab, India`, `eastern sub-Himalayan plains of India`), else `""`.
- `temporal_context`: Explicit period, crop season, or trial duration (`2022–2024`, `rabi season`, `12-week intervention`), else `""`.
- `community_context`: Explicit human subgroup (`Indian adults`, `adults with type 2 diabetes`), else `""`. Do not duplicate in `claim_condition`.'''.strip()


_DOMAIN_ADDENDA: dict[str, str] = {
    'indian_soil_agronomy': '''
# ACTIVE PAPER DOMAIN: INDIAN SOIL & CROP AGRONOMY
In-scope crops: `potato`, `rice`, `wheat`, `pearl millet`, `kodo millet`, `finger millet`, `foxtail millet`, `barnyard millet`, `little millet`, `sorghum`, `chickpea`, `lentil`, `mung bean`, `black gram`, `pigeon pea`, `soybean`, `Indian mustard`, `turmeric`, `fenugreek`. Extract strictly within this soil & crop paper.
1. STRICT SOIL & CROP ANCHOR: Extract ONLY field, greenhouse, or pot findings where a soil property or crop/foliar management practice (soil moisture, organic carbon, pH, biochar, farmyard manure, crop residue retention, mulching, irrigation, tillage, NPK/Zn/Fe fertilization, agronomic biofortification, soil microbial inoculation) affects **soil properties/fertility** OR **crop growth, nutrient uptake, grain/tuber/seed nutrient or antinutrient composition (iron, zinc, protein, starch, vitamin C, phytic acid, curcumin), or yield**. Otherwise return {"claims": []}.
2. CLEAN PRACTICES: For `P1`/`P2`, use explicit base practices (`soil microbial inoculation`, `biochar application`, `farmyard manure application`, `nitrogen application`, `phosphorus application`, `zinc fertilization`, `iron fertilization`); split bundled treatments (`combined phosphorus and potassium application`) and move physical forms/doses (`liquid formulation`, `foliar spray`, `75% dosage`) to `claim_condition`.
3. ACTIVE ONTOLOGIES: Align entities cleanly to `AGRO`, `ENVO`, `PECO`, `TO`, and `ChEBI`.'''.strip(),

    'potato_composition_processing': '''
# ACTIVE PAPER DOMAIN: INDIAN FOOD COMPOSITION & PROCESSING
In-scope foods & dishes: `potato`, `rice`, `millets` (`pearl millet`, `finger millet`, `kodo millet`, `foxtail millet`, `barnyard millet`, `little millet`), `sorghum`, `wheat`, `pulses` (`lentil`, `chickpea`, `mung bean`, `black gram`, `pigeon pea`, `dal`), culinary spices (`turmeric`, `fenugreek`, `black pepper`, `ginger`, `garlic`), and traditional Indian dishes/fermented foods (`idli`, `dosa`, `dahi`, `curd`, `buttermilk`, `pakhoi`, `chyawanprash`, `chapati`, `roti`, `khichdi`, `flatbread`). Extract strictly within this composition & processing paper.
## STRICT FOOD-ANCHOR RULE
1. IN SCOPE: Extract ONLY findings on in-scope foods, dishes, or spices, or clean cooking/processing methods (`boiling`, `steaming`, `soaking`, `leaching`, `fermentation`, `germination`, `milling`, `parboiling`, `roasting`, `frying`, `baking`, `pressure cooking`) altering intrinsic nutrients, antinutrients, or bioactives (iron, zinc, potassium, phosphorus, calcium, phytic acid, tannins, vitamin C, dietary fiber, starch, resistant starch, glycemic index, curcumin, anthocyanins, polyphenols).
2. OUT OF SCOPE (return {"claims": []}): Synthetic binders (`conventional binding agents`), unanchored formulation codes (`F2 snack`), non-food assay calibration, or purely sensory preference scores.
3. PROPERTY vs EFFECT & TRAITS: Use `P7` (`has part`) + `claim_property` for composition (`lentil` -> `iron`, `claim_condition: "germinated"`). Use `P1`/`P2` + `claim_effect` for processing effects on clean nutrient trait endpoints (`vitamin C concentration`, `iron concentration`, `phytic acid concentration`, putting `"in potato"` or `"in millet"` in `claim_condition`). Target `FoodOn`, `CDNO`, `ONS`, `TO`, and `ChEBI`.'''.strip(),

    'potato_human_health': '''
# ACTIVE PAPER DOMAIN: INDIAN DIET & HUMAN HEALTH (REFINED FCN FOOD-ANCHOR GRAMMAR)
In-scope foods & diets: `potato`, `rice`, `wheat`, `chapati`, `millets`, `sorghum`, `pulses`, `lentil`, `chickpea`, `mung bean`, `black gram`, `pigeon pea`, `idli`, `dosa`, `dahi`, `curd`, `buttermilk`, `turmeric`, `curcumin`, `fenugreek`, `black pepper`, `piperine`, `ginger`, `garlic`, `Indian vegetarian diet`, `traditional Indian diet`. Extract strictly within this human nutrition & health paper.
## STRICT FOOD-ANCHOR CONSTRAINT
1. IN SCOPE & ANCHORS: Extract ONLY findings centered on an in-scope food, dish, spice, Indian diet, or a food-linked bioactive (`resistant starch`, `curcumin`, `piperine`, `anthocyanin`, `dietary fiber`, `iron`, `zinc`) explicitly tied to an in-scope food in the same sentence (put `"from <food>"` in `claim_condition`). Move timing states (`postprandial`, `fasting`) into `claim_condition` and keep the biomarker clean (`blood glucose level`, `blood insulin level`). For a food/spice affecting a biomarker without an explicit clinical procedure, prefer clean food subjects (`millet`, `potato`, `lentil`, `rice`) with `P3` rather than inventing ad-hoc `"X consumption"` phrases.
2. STRICT EXCLUSIONS (return {"claims": []}): Never emit abstract `"daily intake"` / `"dietary pattern"` with `P8` without an explicit food or Indian diet subject (for share statements like *"Potatoes contributed 10% of daily vitamin C intake"*, emit `potato` -> `P7` -> `vitamin C` with `claim_property` and `quantitative_value`), and reject standalone biomarker observations with no named food, spice, or Indian diet.
3. ACTIVE ONTOLOGIES: Target `FoodOn`, `CDNO`, `ONS`, `CMO`, `MONDO`, and `ChEBI`.'''.strip(),
}


_DOMAIN_FEW_SHOT_EXAMPLES: dict[str, str] = {
    'indian_soil_agronomy': '''
# WORKED FEW-SHOT EXAMPLE
Sentence [1]: "In a two-year field trial in Punjab, India, organic mulching improved soil moisture and potato tuber yield by 18% by reducing soil evaporation in Kufri Pukhraj."
Output:
```json
{
  "claims": [
    {
      "subject": "organic mulching",
      "predicate_alias": "P1",
      "object": "soil moisture",
      "evidence_sentence_ids": [1],
      "subject_anchor": "organic mulching",
      "object_anchor": "soil moisture",
      "relation_anchor": "improved",
      "fcn_claim": {
        "claim_normalized": "organic mulching increases soil moisture",
        "claim_property": "",
        "claim_effect": "increases soil moisture",
        "claim_effect_type": "soil",
        "claim_mechanism": "by reducing soil evaporation",
        "claim_condition": "",
        "cultivar_or_variety": "Kufri Pukhraj",
        "quantitative_value": "",
        "geographic_context": "Punjab, India",
        "temporal_context": "two-year field trial",
        "community_context": ""
      }
    },
    {
      "subject": "organic mulching",
      "predicate_alias": "P1",
      "object": "potato tuber yield",
      "evidence_sentence_ids": [1],
      "subject_anchor": "organic mulching",
      "object_anchor": "potato tuber yield",
      "relation_anchor": "improved",
      "fcn_claim": {
        "claim_normalized": "organic mulching increases potato tuber yield",
        "claim_property": "",
        "claim_effect": "increases potato tuber yield",
        "claim_effect_type": "agronomy",
        "claim_mechanism": "by reducing soil evaporation",
        "claim_condition": "",
        "cultivar_or_variety": "Kufri Pukhraj",
        "quantitative_value": "18% increase",
        "geographic_context": "Punjab, India",
        "temporal_context": "two-year field trial",
        "community_context": ""
      }
    }
  ]
}
```'''.strip(),

    'potato_composition_processing': '''
# WORKED FEW-SHOT EXAMPLE
Sentence [1]: "Boiling reduced potato vitamin C content by 25% compared with raw tubers, while boiled potato retains dietary fiber."
Output:
```json
{
  "claims": [
    {
      "subject": "boiling",
      "predicate_alias": "P2",
      "object": "vitamin C concentration",
      "evidence_sentence_ids": [1],
      "subject_anchor": "Boiling",
      "object_anchor": "potato vitamin C content",
      "relation_anchor": "reduced",
      "fcn_claim": {
        "claim_normalized": "boiling reduces vitamin c concentration",
        "claim_property": "",
        "claim_effect": "reduces vitamin C concentration",
        "claim_effect_type": "processing",
        "claim_mechanism": "",
        "claim_condition": "in potato; compared with raw tubers",
        "cultivar_or_variety": "",
        "quantitative_value": "25% reduction",
        "geographic_context": "",
        "temporal_context": "",
        "community_context": ""
      }
    },
    {
      "subject": "potato",
      "predicate_alias": "P7",
      "object": "dietary fiber",
      "evidence_sentence_ids": [1],
      "subject_anchor": "boiled potato",
      "object_anchor": "dietary fiber",
      "relation_anchor": "retains",
      "fcn_claim": {
        "claim_normalized": "potato contains dietary fiber",
        "claim_property": "retains dietary fiber",
        "claim_effect": "",
        "claim_effect_type": "",
        "claim_mechanism": "",
        "claim_condition": "boiled",
        "cultivar_or_variety": "",
        "quantitative_value": "",
        "geographic_context": "",
        "temporal_context": "",
        "community_context": ""
      }
    }
  ]
}
```'''.strip(),

    'potato_human_health': '''
# WORKED FEW-SHOT EXAMPLE
Sentence [1]: "Potatoes contain resistant starch, and potato resistant starch lowers postprandial blood glucose in adults with type 2 diabetes."
Output:
```json
{
  "claims": [
    {
      "subject": "potato",
      "predicate_alias": "P7",
      "object": "resistant starch",
      "evidence_sentence_ids": [1],
      "subject_anchor": "Potatoes",
      "object_anchor": "resistant starch",
      "relation_anchor": "contain",
      "fcn_claim": {
        "claim_normalized": "potato contains resistant starch",
        "claim_property": "contains resistant starch",
        "claim_effect": "",
        "claim_effect_type": "",
        "claim_mechanism": "",
        "claim_condition": "",
        "cultivar_or_variety": "",
        "quantitative_value": "",
        "geographic_context": "",
        "temporal_context": "",
        "community_context": ""
      }
    },
    {
      "subject": "resistant starch",
      "predicate_alias": "P3",
      "object": "blood glucose level",
      "evidence_sentence_ids": [1],
      "subject_anchor": "potato resistant starch",
      "object_anchor": "postprandial blood glucose",
      "relation_anchor": "lowers",
      "fcn_claim": {
        "claim_normalized": "resistant starch lowers blood glucose level",
        "claim_property": "",
        "claim_effect": "lowers blood glucose level",
        "claim_effect_type": "metabolism",
        "claim_mechanism": "",
        "claim_condition": "from potato; postprandial",
        "cultivar_or_variety": "",
        "quantitative_value": "",
        "geographic_context": "",
        "temporal_context": "",
        "community_context": "adults with type 2 diabetes"
      }
    }
  ]
}
```'''.strip(),
}


def build_standalone_domain_prompt(domain_id: str | None) -> str:
    """Return a standalone domain prompt (rules + closed-relation core + FCN grammar + worked example) without legacy P-only scope."""
    normalized = normalize_paper_domain(domain_id)
    if normalized is None:
        return ''
    assert normalized in PAPER_DOMAIN_IDS
    return (
        f"{_DOMAIN_ADDENDA[normalized]}\n\n"
        f"{DOMAIN_CLOSED_RELATION_CORE}\n\n"
        f"{FCN_CLAIM_GRAMMAR_INSTRUCTIONS}\n\n"
        f"{_DOMAIN_FEW_SHOT_EXAMPLES[normalized]}"
    )


def domain_prompt_addendum(domain_id: str | None) -> str:
    """Return domain-specific extraction rules plus FCN grammar instructions."""
    normalized = normalize_paper_domain(domain_id)
    if normalized is None:
        return ''
    assert normalized in PAPER_DOMAIN_IDS
    return f"{_DOMAIN_ADDENDA[normalized]}\n\n{FCN_CLAIM_GRAMMAR_INSTRUCTIONS}"
