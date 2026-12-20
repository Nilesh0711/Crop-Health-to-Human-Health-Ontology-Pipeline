import { useState } from 'react'

const CARD_FIELDS = [
  ['category', 'Category'],
  ['alt_names', 'Aliases'],
  ['scientific_name', 'Scientific name'],
  ['varieties', 'Varieties'],
  ['description', 'Description'],
]

function dedupeList(items) {
  const seen = new Set()
  const out = []
  for (const raw of items || []) {
    const text = String(raw || '').trim()
    if (!text) continue
    const low = text.toLowerCase()
    if (!seen.has(low)) {
      seen.add(low)
      out.push(text)
    }
  }
  return out
}

function ChipRow({ label, items, limit = 6 }) {
  const [expanded, setExpanded] = useState(false)
  const list = dedupeList(items)
  if (!list.length) return null
  const shown = expanded ? list : list.slice(0, limit)
  const remaining = list.length - shown.length
  return (
    <div className="skos-row">
      <span className="skos-row-label">{label}</span>
      <span className="skos-chip-list">
        {shown.map(item => (
          <span key={item} className="skos-chip">{item}</span>
        ))}
        {remaining > 0 && (
          <button type="button" className="skos-more-btn" onClick={() => setExpanded(true)}>
            +{remaining} more
          </button>
        )}
        {expanded && list.length > limit && (
          <button type="button" className="skos-more-btn" onClick={() => setExpanded(false)}>
            Show less
          </button>
        )}
      </span>
    </div>
  )
}

function pairValues(pair) {
  if (!Array.isArray(pair) || pair.length !== 2) return [[], []]
  return [dedupeList(pair[0]), dedupeList(pair[1])]
}

export default function EntityCardDetails({ prefLabel, altLabels, hiddenLabels, entityCard, title = '' }) {
  const alts = dedupeList(altLabels)
  const hidden = dedupeList(hiddenLabels)
  const card = entityCard && typeof entityCard === 'object' ? entityCard : null
  const cardRows = card
    ? CARD_FIELDS.map(([key, label]) => {
        const [generated, extracted] = pairValues(card[key])
        return { key, label, generated, extracted }
      }).filter(row => row.generated.length > 0 || row.extracted.length > 0)
    : []

  const hasSkos = Boolean(prefLabel || alts.length > 0 || hidden.length > 0)
  if (!hasSkos && !card) return null

  return (
    <div className="skos-details-body">
      {title && <div className="skos-section-title">{title}</div>}
      {hasSkos && (
        <div className="skos-block">
          {prefLabel && (
            <div className="skos-row">
              <span className="skos-row-label">Preferred label</span>
              <span className="skos-chip-list">
                <span className="skos-chip skos-chip-pref">{prefLabel}</span>
              </span>
            </div>
          )}
          <ChipRow label="Synonyms" items={alts} />
          <ChipRow label="Paper mentions" items={hidden} />
        </div>
      )}
      {card && (
        <div className="entity-card-box">
          <div className="entity-card-header">
            <strong>Entity profile</strong>
            {card.canonical_name && <span> · {card.canonical_name}</span>}
            {card.entity_kind && (
              <span className="meta-pill meta-pill-subtle">
                {String(card.entity_kind).replaceAll('_', ' ')}
              </span>
            )}
          </div>
          {cardRows.length > 0 && (
            <div className="ontology-table-scroll">
              <table className="entity-card-table">
                <thead>
                  <tr>
                    <th style={{ width: '22%' }}>Field</th>
                    <th style={{ width: '39%' }}>Generated (knowledge)</th>
                    <th style={{ width: '39%' }}>Extracted (from paper)</th>
                  </tr>
                </thead>
                <tbody>
                  {cardRows.map(row => (
                    <tr key={row.key}>
                      <td><strong>{row.label}</strong></td>
                      <td>{row.generated.length ? row.generated.join(', ') : <span className="muted">—</span>}</td>
                      <td>{row.extracted.length ? row.extracted.join(', ') : <span className="muted">—</span>}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
