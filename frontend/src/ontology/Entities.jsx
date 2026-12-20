import { useEffect, useState } from 'react'
import { useData, encoded, getTermUrl, Notice, Pagination } from './useData.jsx'
import EntityCardDetails from './EntityCardDetails.jsx'

export default function Entities({ revision, onTerm }) {
  const [query, setQuery] = useState('')
  const [status, setStatus] = useState('classified')
  const [offset, setOffset] = useState(0)
  const [lastCounts, setLastCounts] = useState(null)
  const data = useData(`/ontology/entities?unique=true&q=${encoded(query)}&status=${status}&offset=${offset}&limit=20`, revision)

  useEffect(() => {
    if (data.data?.status_counts) setLastCounts({ query, counts: data.data.status_counts })
  }, [data.data, query])

  const counts = data.data?.status_counts || (lastCounts?.query === query ? lastCounts.counts : null)
  const count = key => counts?.[key]?.toLocaleString() ?? '…'
  const regStats = data.data?.canonical_registry_stats

  return (
    <section className="ontology-panel">
      <h2>Entity registry</h2>
      <div className="ontology-toolbar">
        <input
          aria-label="Search entity mentions"
          placeholder="Search name, alias, mention or identifier"
          value={query}
          onChange={e => { setQuery(e.target.value); setOffset(0) }}
        />
        <select
          aria-label="Entity mapping status"
          value={status}
          onChange={e => { setStatus(e.target.value); setOffset(0) }}
        >
          <option value="classified">All classified — exact or broader ({count('classified')})</option>
          <option value="grounded">Exact concept matches ({count('grounded')})</option>
          <option value="classification">Broader classifications ({count('classification')})</option>
          <option value="review">Related / narrower — review ({count('review')})</option>
          <option value="vocabulary_gap">Unresolved ({count('vocabulary_gap')})</option>
          <option value="all">All entities ({count('all')})</option>
        </select>
      </div>

      {regStats && (
        <p className="muted" style={{ margin: '0 0 12px', fontSize: 12.5 }}>
          Entity registry: {regStats.exact_entities ?? 0} exact entities ·{' '}
          {regStats.broader_phrases ?? 0} broader phrases ·{' '}
          {regStats.entity_cards ?? 0} entity profiles
        </p>
      )}

      <Notice {...data} />
      {data.data?.stale && (
        <p className="ontology-warning">
          Saved mappings use an older scope or reference. Ground saved claims to refresh them.
        </p>
      )}

      <div className="ontology-table-scroll">
        <table>
          <thead>
            <tr>
              <th style={{ width: '48%' }}>Entity</th>
              <th style={{ width: '36%' }}>Ontology alignment</th>
              <th style={{ width: '16%' }}>Occurrences</th>
            </tr>
          </thead>
          <tbody>
            {data.data?.entities.map(entity => {
              const url = getTermUrl(entity.iri)
              const mentionCount = entity.occurrence_count || entity.occurrences?.length || 1
              const docCount = entity.document_count ?? new Set((entity.occurrences || []).map(o => o.document_key).filter(Boolean)).size
              const hasExtraDetails = Boolean(
                entity.entity_card
                || entity.skos_pref_label
                || (entity.skos_alt_labels && entity.skos_alt_labels.length > 0)
                || (entity.skos_hidden_labels && entity.skos_hidden_labels.length > 0)
                || (entity.occurrences && entity.occurrences.length > 0)
              )
              return (
                <tr key={entity.id}>
                  <td>
                    <strong>{entity.label}</strong>
                    {entity.kind && entity.kind !== 'concept' && (
                      <span className="muted" style={{ display: 'block', fontSize: 11, marginTop: 2 }}>
                        {entity.kind}
                      </span>
                    )}
                    {entity.occurrences?.[0]?.endpoint_context && (
                      <span className="muted" style={{ display: 'block', fontSize: 11, marginTop: 2 }}>
                        Context: {entity.occurrences[0].endpoint_context}
                      </span>
                    )}
                    {hasExtraDetails && (
                      <details className="entity-skos-details">
                        <summary>Details</summary>
                        <EntityCardDetails
                          prefLabel={entity.skos_pref_label}
                          altLabels={entity.skos_alt_labels}
                          hiddenLabels={entity.skos_hidden_labels}
                          entityCard={entity.entity_card}
                        />
                        {entity.occurrences?.length > 0 && (
                          <div className="entity-occ-preview">
                            <strong>Paper mentions:</strong>
                            <ul>
                              {entity.occurrences.slice(0, 5).map(occ => (
                                <li key={occ.id}>
                                  {occ.document_key}
                                  {occ.source_page ? ` · p. ${occ.source_page}` : ''}
                                  {occ.role ? ` · ${occ.role}` : ''}
                                  {occ.display_mention && occ.display_mention !== entity.label ? ` ("${occ.display_mention}")` : ''}
                                </li>
                              ))}
                              {entity.occurrences.length > 5 && (
                                <li className="muted">+{entity.occurrences.length - 5} more occurrences</li>
                              )}
                            </ul>
                          </div>
                        )}
                      </details>
                    )}
                  </td>
                  <td>
                    {entity.iri ? (
                      <>
                        {url ? (
                          <a
                            href={url}
                            target="_blank"
                            rel="noreferrer"
                            className="term-link"
                            style={{ color: '#000000', fontWeight: 600, textDecoration: 'underline' }}
                            onClick={() => onTerm?.(entity.iri)}
                          >
                            {entity.concept_label || entity.label}
                          </a>
                        ) : (
                          <button
                            type="button"
                            className="term-link"
                            style={{ color: '#000000', fontWeight: 600 }}
                            onClick={() => onTerm?.(entity.iri)}
                          >
                            {entity.concept_label || entity.label}
                          </button>
                        )}{' '}
                        <small className="muted">· {entity.mapping}</small>
                      </>
                    ) : (
                      <span className="muted">No defensible term yet</span>
                    )}
                  </td>
                  <td>
                    <span className="muted" style={{ fontSize: 12 }}>
                      {mentionCount} {mentionCount === 1 ? 'mention' : 'mentions'}
                      {docCount > 0 ? ` · ${docCount} ${docCount === 1 ? 'paper' : 'papers'}` : ''}
                    </span>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      {data.data && !data.data.total && <p>No matching entities.</p>}
      {data.data && <Pagination {...data.data} onChange={setOffset} />}
    </section>
  )
}
