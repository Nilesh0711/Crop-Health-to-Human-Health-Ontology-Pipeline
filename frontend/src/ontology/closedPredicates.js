export const closedPredicateList = [
  {
    "alias": "P1",
    "id": "RO:0019001",
    "iri": "http://purl.obolibrary.org/obo/RO_0019001",
    "display_label": "positively regulates characteristic",
    "upstream_label": "positively regulates characteristic",
    "effective_domain": [
      "process"
    ],
    "effective_range": [
      "characteristic"
    ],
    "directed": true,
    "admission_rule": "A process or experimental intervention (in subject) explicitly causes a characteristic (in object) to increase in intensity or magnitude. Bare organisms, cultivars, chemicals, or organs cannot be the subject of P1.",
    "definition": "A relationship that holds between a process and a characteristic in which process (P) positively regulates characteristic (C) iff:\u00a0P results in an increase in the intensity or magnitude of C."
  },
  {
    "alias": "P2",
    "id": "RO:0019002",
    "iri": "http://purl.obolibrary.org/obo/RO_0019002",
    "display_label": "negatively regulates characteristic",
    "upstream_label": "negatively regulates characteristic",
    "effective_domain": [
      "process"
    ],
    "effective_range": [
      "characteristic"
    ],
    "directed": true,
    "admission_rule": "A process or experimental intervention (in subject) explicitly causes a characteristic (in object) to decrease in intensity or magnitude. Bare organisms, cultivars, chemicals, or organs cannot be the subject of P2.",
    "definition": "A relationship that holds between a process and a characteristic in which process (P) negatively regulates characteristic (C) iff:\u00a0P results in a decrease in the intensity or magnitude of C."
  },
  {
    "alias": "P3",
    "id": "RO:0002566",
    "iri": "http://purl.obolibrary.org/obo/RO_0002566",
    "display_label": "causally influences",
    "upstream_label": "causally influences",
    "effective_domain": [
      "continuant"
    ],
    "effective_range": [
      "continuant"
    ],
    "directed": true,
    "admission_rule": "The source explicitly asserts a causal effect between eligible continuant endpoints. Statistical significance or factor-level variation alone is insufficient.",
    "definition": "The entity or characteristic A is causally upstream of the entity or characteristic B, A having an effect on B. An entity corresponds to any biological type of entity as long as a mass is measurable. A characteristic corresponds to a particular specificity of an entity (e.g., phenotype, shape, size)."
  },
  {
    "alias": "P4",
    "id": "RO:0002411",
    "iri": "http://purl.obolibrary.org/obo/RO_0002411",
    "display_label": "causally upstream of",
    "upstream_label": "causally upstream of",
    "effective_domain": [
      "occurrent"
    ],
    "effective_range": [
      "occurrent"
    ],
    "directed": true,
    "admission_rule": "The source explicitly asserts a causal link between occurrents (processes) with the required upstream definition.",
    "definition": "p is causally upstream of q iff p is causally related to q, the end of p precedes the end of q, and p is not an occurrent part of q."
  },
  {
    "alias": "P5",
    "id": "RO:0002610",
    "iri": "http://purl.obolibrary.org/obo/RO_0002610",
    "display_label": "correlated with",
    "upstream_label": "correlated with",
    "effective_domain": [],
    "effective_range": [],
    "directed": false,
    "admission_rule": "The source explicitly reports statistical dependence or correlation between two variables (symmetric relationship).",
    "definition": "A relationship that holds between two entities, where the entities exhibit a statistical dependence relationship. The entities may be statistical variables, or they may be other kinds of entities such as diseases, chemical entities or processes."
  },
  {
    "alias": "P6",
    "id": "RO:0003000",
    "iri": "http://purl.obolibrary.org/obo/RO_0003000",
    "display_label": "produces",
    "upstream_label": "produces",
    "effective_domain": [
      "material entity"
    ],
    "effective_range": [
      "material entity"
    ],
    "directed": true,
    "admission_rule": "A material entity produces a material output through a process occurring in that producer.",
    "definition": "a produces b if some process that occurs_in a has_output b, where a and b are material entities. Examples: hybridoma cell line produces monoclonal antibody reagent; chondroblast produces avascular GAG-rich matrix."
  },
  {
    "alias": "P7",
    "id": "BFO:0000051",
    "iri": "http://purl.obolibrary.org/obo/BFO_0000051",
    "display_label": "has part",
    "upstream_label": "has part",
    "effective_domain": [],
    "effective_range": [],
    "directed": true,
    "admission_rule": "The source asserts whole-to-part composition (put the whole in subject and the part in object).",
    "definition": "a core relation that holds between a whole and its part"
  },
  {
    "alias": "P8",
    "id": "RO:0002233",
    "iri": "http://purl.obolibrary.org/obo/RO_0002233",
    "display_label": "has input",
    "upstream_label": "has input",
    "effective_domain": [
      "occurrent",
      "process"
    ],
    "effective_range": [
      "continuant"
    ],
    "directed": true,
    "admission_rule": "A process (in subject, including dietary intake or ingestion) has the source-described material continuant input (in object, such as a food, nutrient, or food additive). Do not use P3 when the object is an intake or exposure process.",
    "definition": "p has input c iff: p is a process, c is a material entity, c is a participant in p, c is present at the start of p, and the state of c is modified during p."
  },
  {
    "alias": "P9",
    "id": "RO:0002234",
    "iri": "http://purl.obolibrary.org/obo/RO_0002234",
    "display_label": "has output",
    "upstream_label": "has output",
    "effective_domain": [
      "occurrent"
    ],
    "effective_range": [
      "continuant"
    ],
    "directed": true,
    "admission_rule": "A process (in subject) has the specified continuant output (in object).",
    "definition": "p has output c iff c is a participant in p, c is present at the end of p, and c is not present in the same state at the beginning of p."
  },
  {
    "alias": "P10",
    "id": "RO:0003302",
    "iri": "http://purl.obolibrary.org/obo/RO_0003302",
    "display_label": "causes or contributes to condition",
    "upstream_label": "causes or contributes to condition",
    "effective_domain": [],
    "effective_range": [],
    "directed": true,
    "admission_rule": "An explicit exposure, chemical/substance, or biological factor (in subject) causally produces or contributes to a stated disease or abnormal phenotype/condition (in object). Never use P10 for neutral physiological measurements (use P1/P2), mere epidemiological associations without causal assertion, or hedged possibility.",
    "definition": "A relationship between an entity (e.g. a genotype, genetic variation, chemical, or environmental exposure) and a condition (a phenotype or disease), where the entity has some causal or contributing role that influences the condition."
  },
  {
    "alias": "P11",
    "id": "RO:0002213",
    "iri": "http://purl.obolibrary.org/obo/RO_0002213",
    "display_label": "positively regulates",
    "upstream_label": "positively regulates",
    "effective_domain": [
      "occurrent",
      "process"
    ],
    "effective_range": [
      "occurrent",
      "process"
    ],
    "directed": true,
    "admission_rule": "A process or intervention (in subject) explicitly increases the rate or magnitude of execution of a biological process (in object), such as transport, secretion, excretion, or synthesis. Both subject and object must be processes.",
    "definition": "p positively regulates q iff p regulates q, and p increases the rate or magnitude of execution of q."
  },
  {
    "alias": "P12",
    "id": "RO:0002212",
    "iri": "http://purl.obolibrary.org/obo/RO_0002212",
    "display_label": "negatively regulates",
    "upstream_label": "negatively regulates",
    "effective_domain": [
      "occurrent",
      "process"
    ],
    "effective_range": [
      "occurrent",
      "process"
    ],
    "directed": true,
    "admission_rule": "A process or intervention (in subject) explicitly decreases the rate or magnitude of execution of a biological process (in object), such as transport, secretion, excretion, synthesis, or reabsorption. Both subject and object must be processes.",
    "definition": "p negatively regulates q iff p regulates q, and p decreases the rate or magnitude of execution of q."
  }
]
