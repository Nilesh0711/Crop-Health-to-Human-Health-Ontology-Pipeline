import { useEffect, useState } from 'react'
import { closedPredicateList } from './closedPredicates.js'
import { useData, encoded, Link, Notice, Pagination, label } from './useData.jsx'

const kinds = [['class', 'Classes'], ['object_property', 'Object properties']]
const extractionProperties = new Map(closedPredicateList.map(property => [property.iri, property]))

const establishedOntologySections = [
  {
    id: 'soil',
    title: 'Indian Soil & Crop Agronomy',
    items: [
      {
        name: 'Environment Ontology',
        prefix: 'ENVO',
        ontobeeUrl: 'https://ontobee.org/ontology/ENVO',
        owlUrl: 'http://purl.obolibrary.org/obo/envo.owl',
        scope: 'Soil chemistry and field environment',
      },
      {
        name: 'Agronomy Ontology',
        prefix: 'AGRO',
        ontobeeUrl: 'https://ontobee.org/ontology/AGRO',
        owlUrl: 'http://purl.obolibrary.org/obo/agro.owl',
        scope: 'Manure, biochar, tillage, crop residue',
      },
      {
        name: 'Plant Experimental Conditions Ontology',
        prefix: 'PECO',
        ontobeeUrl: 'https://ontobee.org/ontology/PECO',
        owlUrl: 'http://purl.obolibrary.org/obo/peco.owl',
        scope: 'Agronomic treatments and exposures',
      },
      {
        name: 'Plant Trait Ontology',
        prefix: 'TO',
        ontobeeUrl: 'https://ontobee.org/ontology/TO',
        owlUrl: 'http://purl.obolibrary.org/obo/to.owl',
        scope: 'Crop yield, mineral and starch traits',
      },
      {
        name: 'Plant Ontology',
        prefix: 'PO',
        ontobeeUrl: 'https://ontobee.org/ontology/PO',
        owlUrl: 'http://purl.obolibrary.org/obo/po.owl',
        scope: 'Seed germination stage and plant parts',
      },
      {
        name: 'CGIAR Crop Ontologies',
        prefix: 'CO_320–CO_357',
        ontobeeUrl: 'https://cropontology.org/',
        linkLabel: 'Crop Ontology',
        owlUrl: 'https://cropontology.org/ontology/CO_327/Pearl%20millet/owl',
        owlLabel: 'co_*.owl',
        scope: 'Rice, wheat, sorghum, millets, potato and pulses',
      },
      {
        name: 'FAO AGROVOC',
        prefix: 'AGROVOC',
        ontobeeUrl: 'https://agrovoc.fao.org/',
        linkLabel: 'FAO',
        owlUrl: 'https://agrovoc.fao.org/latestAgrovoc/agrovoc_core.nt.zip',
        owlLabel: 'agrovoc_core.nt.zip',
        scope: 'Biochar, nutrient use efficiency and agronomy',
      },
    ],
  },
  {
    id: 'food_processing',
    title: 'Food Composition & Processing',
    items: [
      {
        name: 'Food Ontology',
        prefix: 'FOODON',
        ontobeeUrl: 'https://ontobee.org/ontology/FOODON',
        owlUrl: 'http://purl.obolibrary.org/obo/foodon.owl',
        scope: 'Foods, dishes, cooking and fermentation',
      },
      {
        name: 'Compositional Dietary Nutrition Ontology',
        prefix: 'CDNO',
        ontobeeUrl: 'https://ontobee.org/ontology/CDNO',
        owlUrl: 'http://purl.obolibrary.org/obo/cdno.owl',
        scope: 'Dietary nutrients, fibre and starch',
      },
      {
        name: 'Ontology for Nutritional Studies',
        prefix: 'ONS',
        ontobeeUrl: 'https://ontobee.org/ontology/ONS',
        owlUrl: 'http://purl.obolibrary.org/obo/ons.owl',
        scope: 'Dietary intake and food patterns',
      },
      {
        name: 'TransformON',
        prefix: 'TFO',
        ontobeeUrl: 'https://www.ebi.ac.uk/ols4/ontologies/tfo',
        linkLabel: 'OLS4',
        owlUrl: 'https://forge.inrae.fr/PO2-Tools/TransformON/',
        owlLabel: 'TransformON',
        scope: 'Germination, soaking, glycemic index and processing',
      },
      {
        name: 'Indian Food & Agronomy Extension',
        prefix: 'ISCH',
        ontobeeUrl: 'https://github.com/fkg-india/foodcomputing-ashoka-resources',
        linkLabel: 'FKG.in',
        owlUrl: 'https://w3id.org/indian-soil-crop-health/',
        owlLabel: 'indian_food_agro_ext.ttl',
        scope: 'Pakhoi, idli, Indian dishes, millets and soil practices',
      },
    ],
  },
  {
    id: 'human_health',
    title: 'Indian Diet & Human Health',
    items: [
      {
        name: 'Clinical Measurement Ontology',
        prefix: 'CMO',
        ontobeeUrl: 'https://ontobee.org/ontology/CMO',
        owlUrl: 'http://purl.obolibrary.org/obo/cmo.owl',
        scope: 'Clinical and glycemic biomarkers',
      },
      {
        name: 'Mondo Disease Ontology',
        prefix: 'MONDO',
        ontobeeUrl: 'https://ontobee.org/ontology/MONDO',
        owlUrl: 'http://purl.obolibrary.org/obo/mondo.owl',
        scope: 'Human diseases and conditions',
      },
    ],
  },
  {
    id: 'cross_domain',
    title: 'Chemistry & Core Relations',
    items: [
      {
        name: 'Chemical Entities of Biological Interest',
        prefix: 'CHEBI',
        ontobeeUrl: 'https://ontobee.org/ontology/CHEBI',
        owlUrl: 'http://purl.obolibrary.org/obo/chebi.owl',
        scope: 'Vitamins, polyphenols and ions',
      },
      {
        name: 'Relation Ontology & Basic Formal Ontology',
        prefix: 'RO / BFO',
        ontobeeUrl: 'https://ontobee.org/ontology/RO',
        owlUrl: 'http://purl.obolibrary.org/obo/ro.owl',
        scope: '12 closed extraction relations',
      },
    ],
  },
]

const totalEstablished = establishedOntologySections.reduce((sum, section) => sum + section.items.length, 0)

function renderOntobeeNode(steps, index, currentTerm, children, onSelect) {
  if (index >= steps.length - 1) {
    const hasChildren = Boolean(children && children.length > 0)
    return (
      <li key={currentTerm.iri} className="ontobee-current">
        <span className="ontobee-current-label">
          <strong>{currentTerm.label}</strong>{' '}
          {currentTerm.id && <span className="muted">[{currentTerm.id}]</span>}
        </span>
        {hasChildren && (
          <ul>
            {children.map(child => (
              <li key={child.iri}>
                <button
                  type="button"
                  className="term-link"
                  onClick={() => onSelect(child.iri)}
                >
                  {child.label}
                </button>
                {child.id && <span className="muted"> [{child.id}]</span>}
              </li>
            ))}
          </ul>
        )}
      </li>
    )
  }

  const step = steps[index]
  return (
    <li key={step.iri}>
      <button
        type="button"
        className="term-link"
        onClick={() => onSelect(step.iri)}
      >
        {step.label}
      </button>
      {step.id && <span className="muted"> [{step.id}]</span>}
      <ul>
        {renderOntobeeNode(steps, index + 1, currentTerm, children, onSelect)}
      </ul>
    </li>
  )
}

function OntobeeHierarchy({ term, onSelect }) {
  const paths = term.lineage_paths && term.lineage_paths.length > 0
    ? term.lineage_paths
    : [[{ iri: term.iri, label: term.label, id: term.id }]]

  return (
    <section className="ontobee-hierarchy" aria-label="Class hierarchy">
      <h3>{term.kind === 'class' ? 'Class Hierarchy' : 'Property Hierarchy'}</h3>
      {paths.map((path, idx) => (
        <div key={idx} className="ontobee-path-block">
          {paths.length > 1 && (
            <div className="muted" style={{ fontSize: 11, marginBottom: 4 }}>
              Lineage {idx + 1}:
            </div>
          )}
          <ul className="ontobee-tree">
            {renderOntobeeNode(path, 0, term, term.children, onSelect)}
          </ul>
        </div>
      ))}
    </section>
  )
}

function TermDetails({ iri, onSelect, revision }) {
  const term = useData(iri ? `/ontology/term?iri=${encoded(iri)}` : null, revision)

  if (!iri) {
    return (
      <article className="ontology-introduction">
        <h2>Reference Ontologies</h2>
        <p>Select a class or relation on the left, or search by name or ID, to view its definition and hierarchy.</p>
      </article>
    )
  }

  if (!term.data) return <article><Notice {...term} /></article>
  const t = term.data
  const extractionProperty = extractionProperties.get(t.iri)
  const termUse = t.kind === 'object_property'
    ? extractionProperty ? `${extractionProperty.alias} · Approved for extraction` : 'Reference property'
    : t.selectable ? 'Selectable established ontology term' : 'Supporting ancestor term'
  const ontoPrefix = t.id && t.id.includes(':') && t.iri?.startsWith('http://purl.obolibrary.org/obo/')
    ? t.id.split(':')[0]
    : null
  const ontobeeTermUrl = ontoPrefix
    ? `https://ontobee.org/ontology/${ontoPrefix === 'BFO' ? 'RO' : ontoPrefix}?iri=${encodeURIComponent(t.iri)}`
    : null

  return (
    <article className="ontology-term" aria-label="Selected ontology term">
      <h2>{t.label}</h2>
      <p className="term-identifier">
        <Link iri={t.iri}>{t.id}</Link>{' '}
        {ontobeeTermUrl && (
          <>
            · <Link iri={ontobeeTermUrl}>Ontobee</Link>{' '}
          </>
        )}
        <span className="muted">{t.origin === 'project_schema' ? 'Application metadata' : termUse}</span>
      </p>

      {/* Ontobee-style Class Hierarchy */}
      <OntobeeHierarchy term={t} onSelect={onSelect} />

      <dl className="term-fields">
        <dt>Definition</dt>
        <dd>{t.definition || 'No textual definition supplied in this reference fragment.'}</dd>
            {!!t.obo_unique_labels?.length && <><dt>Upstream unique labels</dt><dd>{t.obo_unique_labels.join('; ')}</dd></>}
            {!!t.inverse_of?.length && <><dt>Inverse of</dt><dd>{t.inverse_of.map(i => <button key={i} type="button" className="term-link" onClick={() => onSelect(i)}>{label(i)}</button>)}</dd></>}
        {!!t.usage_notes?.length && <><dt>Upstream usage notes</dt><dd>{t.usage_notes.map(note => <p key={note}>{note}</p>)}</dd></>}
        {!!t.comments?.length && <><dt>Upstream comments</dt><dd>{t.comments.map(comment => <p key={comment}>{comment}</p>)}</dd></>}
        {t.direct_use_allowed === false && <><dt>Application use</dt><dd>Broader classification only; direct assertion is not permitted by upstream usage guidance.</dd></>}
        {!!t.exact_synonyms?.length && (
          <>
            <dt>Exact synonyms</dt>
            <dd>{t.exact_synonyms.join('; ')}</dd>
          </>
        )}
        {!!t.related_synonyms?.length && (
          <>
            <dt>Related synonyms</dt>
            <dd>{t.related_synonyms.join('; ')}</dd>
          </>
        )}
        {!t.exact_synonyms?.length && !t.related_synonyms?.length && !!t.synonyms?.length && (
          <>
            <dt>Synonyms</dt>
            <dd>{t.synonyms.join('; ')}</dd>
          </>
        )}
        {t.kind !== 'class' && (
          <>
            <dt>Domain</dt>
            <dd>
              {t.domain.map(i => (
                <button key={i} type="button" className="term-link" onClick={() => onSelect(i)}>
                  {label(i)}
                </button>
              ))}
              {!t.domain.length && 'Not declared in this fragment'}
            </dd>
            <dt>Range / datatype</dt>
            <dd>
              {t.range.map(i => <span key={i}>{label(i)} </span>)}
              {!t.range.length && 'Not declared in this fragment'}
            </dd>
          </>
        )}
      </dl>

      <section style={{ marginTop: 24, borderTop: '1px solid #d8dde1', paddingTop: 14 }}>
        <h3>Reference and identifiers</h3>
        <p className="break-word">{t.iri}</p>
        <p className="muted" style={{ fontSize: 13 }}>
          {t.origin === 'established_ontology'
            ? 'Imported from an established OBO Foundry ontology.'
            : t.origin === 'project_schema'
            ? 'Application bookkeeping metadata; not a scientific grounding class or relation.'
            : 'Locally imported reference module. Consult its recorded source and selection rationale.'}
        </p>
        <ul>
          {(t.sources || []).map(source => (
            <li key={source}><Link iri={source} /></li>
          ))}
        </ul>
      </section>
    </article>
  )
}

export default function TermBrowser({ selected, onSelect, revision, status: externalStatus }) {
  const localStatus = useData(!externalStatus ? '/ontology/status' : null, revision)
  const statusData = externalStatus || localStatus.data
  const [kind, setKind] = useState('class')
  const [query, setQuery] = useState('')
  const [search, setSearch] = useState('')
  const [offset, setOffset] = useState(0)
  const isObjectPropTab = kind === 'object_property'

  const selectedTerm = useData(selected ? `/ontology/term?iri=${encoded(selected)}` : null, revision)

  useEffect(() => {
    const term = selectedTerm.data
    if (term?.kind === 'class' || term?.kind === 'object_property') {
      setKind(term.kind)
    }
  }, [selectedTerm.data])

  useEffect(() => {
    const timer = setTimeout(() => { setSearch(query); setOffset(0) }, 250)
    return () => clearTimeout(timer)
  }, [query])

  const data = useData(
    isObjectPropTab ? null : `/ontology/terms?kind=class&q=${encoded(search)}&offset=${offset}&limit=40`,
    revision,
  )
  const matchingExtractionProperties = closedPredicateList.filter(property => (
    [property.alias, property.id, property.display_label].some(value => value.toLowerCase().includes(search.trim().toLowerCase()))
  ))

  return (
    <div className="ontology-view-container">
      {/* Top Table: Established Ontologies (collapsible dropdown, hidden by default) */}
      <section className="ontology-established-overview" style={{ marginBottom: 16 }}>
        <details>
          <summary style={{ cursor: 'pointer', fontWeight: 600, fontSize: 14 }}>
            Established reference ontologies ({totalEstablished})
          </summary>
          <div style={{ marginTop: 8 }}>
            <div className="ontology-table-scroll">
              <table className="established-ontologies-table">
                <thead>
                  <tr>
                    <th style={{ width: '32%' }}>Ontology</th>
                    <th style={{ width: '12%' }}>Prefix</th>
                    <th style={{ width: '22%' }}>Links</th>
                    <th style={{ width: '34%' }}>Scope</th>
                  </tr>
                </thead>
                {establishedOntologySections.map(section => (
                  <tbody key={section.id}>
                    <tr className="ontology-domain-group-row">
                      <th colSpan={4}>{section.title}</th>
                    </tr>
                    {section.items.map(ont => (
                      <tr key={ont.prefix}>
                        <td><strong>{ont.name}</strong></td>
                        <td><code>{ont.prefix}</code></td>
                        <td style={{ fontSize: 12 }}>
                          <Link iri={ont.ontobeeUrl}>{ont.linkLabel || 'Ontobee'}</Link>
                          {' · '}
                          <Link iri={ont.owlUrl}>{ont.owlLabel || ont.owlUrl.split('/').pop()}</Link>
                        </td>
                        <td style={{ fontSize: 12.5 }}>{ont.scope}</td>
                      </tr>
                    ))}
                  </tbody>
                ))}
              </table>
            </div>
          </div>
        </details>
      </section>

      {/* Main Two-Column Ontology Browser */}
      <div className="ontology-browser">
        <aside aria-label="Ontology term navigation">
          <div className="ontology-kinds">
            {kinds.map(([key, name]) => {
              const count = key === 'object_property' ? closedPredicateList.length : statusData?.term_counts?.[key]
              return (
                <button
                  key={key}
                  type="button"
                  className={kind === key ? 'active' : ''}
                  onClick={() => { setKind(key); setOffset(0) }}
                >
                  {count != null ? `${name} (${count.toLocaleString()})` : name}
                </button>
              )
            })}
          </div>

          <label className="search-label">
            Search terms
            <input
              value={query}
              onChange={e => setQuery(e.target.value)}
              placeholder={isObjectPropTab ? 'Relation name, alias or identifier' : 'Name, synonym or identifier'}
            />
          </label>

          {!isObjectPropTab && <Notice {...data} />}

          <ul className="ontology-tree">
            {isObjectPropTab ? matchingExtractionProperties.map(property => (
              <li key={property.iri} className={selected === property.iri ? 'ontology-tree-row selected' : 'ontology-tree-row'}>
                <button type="button" className="term-link" onClick={() => onSelect(property.iri)}>
                  {property.display_label}
                </button>
                <small className="muted"> {property.alias} · {property.id}</small>
              </li>
            )) : data.data?.terms?.map(term => (
              <li key={term.iri} className={selected === term.iri ? 'ontology-tree-row selected' : 'ontology-tree-row'}>
                <button type="button" className="term-link" onClick={() => onSelect(term.iri)}>
                  {term.label}
                </button>
                <small className="muted"> {term.id}</small>
              </li>
            ))}
          </ul>

          {isObjectPropTab && !matchingExtractionProperties.length && <p className="muted">No matching extraction relations.</p>}
          {!isObjectPropTab && data.data && !data.data.total && <p className="muted">No matching terms in this reference.</p>}
          {!isObjectPropTab && data.data && <Pagination {...data.data} onChange={setOffset} />}
        </aside>

        <TermDetails iri={selected} onSelect={onSelect} revision={revision} />
      </div>
    </div>
  )
}
