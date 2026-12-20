import { useEffect, useState } from 'react'
import { useData, encoded, getPdfUrl, getTermUrl, Notice, Pagination } from './useData.jsx'
import { isStaticViewer, request } from '../lib/api.js'
import DefinitionContext from './DefinitionContext.jsx'
import EntityCardDetails from './EntityCardDetails.jsx'

const domainLabels = {
  indian_soil_agronomy: 'Indian Soil & Potato Agronomy',
  potato_composition_processing: 'Potato Composition & Processing',
  potato_human_health: 'Potato Nutrition & Human Health',
}

function fcnEntries(fcn, domain) {
  const src = fcn && typeof fcn === 'object' ? fcn : null
  const domainText = domainLabels[domain] || domain
  if (!src && !domainText) return []
  return [
    ['claim_normalized', src?.claim_normalized],
    ['claim_property', src?.claim_property],
    ['claim_effect', src?.claim_effect],
    ['claim_effect_type', src?.claim_effect_type],
    ['claim_mechanism', src?.claim_mechanism],
    ['claim_condition', src?.claim_condition],
    ['cultivar_or_variety', src?.cultivar_or_variety],
    ['quantitative_value', src?.quantitative_value],
    ['geographic_context', src?.geographic_context],
    ['temporal_context', src?.temporal_context],
    ['community_context', src?.community_context],
    ['domain', domainText],
  ]
}

function countFilledFcn(fields) {
  return fields.filter(([key, val]) => key !== 'domain' && String(val || '').trim().length > 0).length
}

function hasBindingDetails(binding) {
  if (!binding || typeof binding !== 'object') return false
  return Boolean(
    binding.entity_card
    || binding.skos_pref_label
    || (binding.skos_alt_labels && binding.skos_alt_labels.length > 0)
    || (binding.skos_hidden_labels && binding.skos_hidden_labels.length > 0)
  )
}

function ExtractionReview({ row, pdf, disabled, canReview, onRefresh }) {
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const warnings = row.extraction_warnings || []
  if (!warnings.length && !row.extraction_review) return null
  async function decide(status) {
    setBusy(true); setError('')
    try {
      await request(`/ontology/pdfs/${encoded(pdf.id)}/claims/${encoded(row.candidate_id)}/review`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ role: 'extraction', extraction_status: status, note, expected_revision: row.revision }),
      })
      setNote(''); onRefresh?.()
    } catch (e) { setError(e.message) } finally { setBusy(false) }
  }
  return <details className="ontology-warning">
    <summary>Extraction review: {row.extraction_review_status || 'held'}</summary>
    <ul>{warnings.map((w, i) => <li key={i}>{w.message}{w.source_text && <blockquote>{w.source_text}</blockquote>}</li>)}</ul>
    <p>Entity mappings remain available. A hold prevents automatic sharing and downstream eligibility.</p>
    {canReview && <><label>Review note<textarea value={note} onChange={e => setNote(e.target.value)} maxLength={2000} /></label>
    <div className="ontology-toolbar">
      <button disabled={disabled || !pdf || busy || note.trim().length < 3} onClick={() => decide('accepted')}>Accept extraction</button>
      <button disabled={disabled || !pdf || busy || note.trim().length < 3} onClick={() => decide('rejected')}>Reject extraction</button>
    </div></>}
    <p className="muted">Acceptance confirms the extraction only; it does not approve mappings or scientific truth.</p>
    {error && <p role="alert">{error}</p>}
  </details>
}

function MappingConsistency({ row }) {
  if (!row.mapping_consistency_warnings?.length) return null
  return <details className="ontology-warning">
    <summary>Grounding consistency: needs mapping review</summary>
    <p>Conflicting mappings prevent sharing and downstream eligibility. Review the affected mappings below; accepting extraction does not resolve this conflict.</p>
    {row.mapping_consistency_warnings.map((warning, index) => <div key={index}>
      <strong>{warning.role}</strong>: {warning.message}
      <ul>{(warning.decisions || []).map(decision => <li key={decision.candidate_id}>
        {decision.candidate_id}: {decision.iri || 'Unresolved'} · {decision.mapping}
        {decision.denotation ? ` · ${decision.denotation}` : ''}
      </li>)}</ul>
    </div>)}
  </details>
}

export default function MappingReview({ revision, onRefresh, pdfs, onTerm, canReview = false }) {
  const [offset, setOffset] = useState(0)
  const [extractedOffset, setExtractedOffset] = useState(0)
  const [query, setQuery] = useState('')
  const [document, setDocument] = useState('')
  const [viewMode, setViewMode] = useState('grouped')
  const completedPdfs = pdfs.filter(p => p.status === 'completed')
  const data = useData(
    `/ontology/assertions?scope=in_scope&grouped=${viewMode === 'grouped' ? 'true' : 'false'}&q=${encoded(query)}&document=${encoded(document)}&offset=${offset}&limit=15`,
    revision,
  )
  const extracted = useData(
    isStaticViewer() ? null : `/ontology/extracted-claims?q=${encoded(query)}&document=${encoded(document)}&offset=${extractedOffset}&limit=15`,
    revision,
  )
  useEffect(() => { setOffset(0); setExtractedOffset(0) }, [document, query, viewMode])
  useEffect(() => {
    if (document && !pdfs.some(p => p.title === document && p.status === 'completed')) setDocument('')
  }, [document, pdfs])
  const extractedClaims = extracted.data?.claims || []
  const totalExtracted = extracted.data?.total || 0
  const canonicalClaims = Array.isArray(data.data?.canonical_claims) ? data.data.canonical_claims : []
  const canonicalSummary = data.data?.canonical_summary || null
  const isGroupedResponse = canonicalClaims.length > 0 || data.data?.grouped === true
  const totalGrounded = data.data?.total || 0
  return <section className="ontology-panel"><h2>All claims</h2>
    <div className="ontology-toolbar"><input aria-label="Search assertions" placeholder="Search claims" value={query} onChange={e => setQuery(e.target.value)} />
      <select aria-label="Source document" value={document} onChange={e => setDocument(e.target.value)}><option value="">All documents</option>{completedPdfs.map(p => <option key={p.id} value={p.title}>{p.title}</option>)}</select>
      <select aria-label="Claim view" value={viewMode} onChange={e => { setViewMode(e.target.value); setOffset(0) }}>
        <option value="grouped">Unique claims (deduplicated)</option>
        <option value="individual">All paper mentions</option>
      </select>
    </div>
    <Notice {...data} />
    <Notice error={extracted.error} loading={extracted.loading && !data.loading} />
    {canonicalSummary && isGroupedResponse && (
      <p className="muted" style={{ margin: '0 0 12px', fontSize: 12.5 }}>
        {canonicalSummary.canonical_claims} unique claims · {canonicalSummary.total_assertions} total claims · {canonicalSummary.unique_entities ?? 0} unique entities · {canonicalSummary.total_entities ?? (canonicalSummary.total_assertions * 2)} total entities
      </p>
    )}
    {data.data?.stale && <p className="ontology-warning">Saved claims or ontology reference changed. Reground saved claims in Runs to refresh.</p>}
    {!!data.data?.unprocessed_documents?.length && !totalExtracted && !query && !document && (
      <details><summary>Saved documents awaiting ontology grounding ({data.data.unprocessed_documents.length})</summary>
        <ul>{data.data.unprocessed_documents.map(d => <li key={d}>{d}</li>)}</ul>
        <p>Use Ground saved claims in Runs.</p>
      </details>
    )}
    {extractedClaims.length > 0 && <div style={{ marginBottom: 20 }}>
      <div className="ontology-section-heading" style={{ marginBottom: 8 }}>
        <h3>Extracted claims awaiting ontology grounding ({totalExtracted})</h3>
        <span className="muted">Click Ground saved claims in Runs to map entities to ontology terms.</span>
      </div>
      {extractedClaims.map(item => {
        const c = item.claim || {}
        const pdf = pdfs.find(p => p.title === item.document_key)
        const key = `extracted-${item.document_key}-${item.candidate_id}`
        const observation = c.measured_comparison
        const symmetric = c.predicate_alias === 'P5' || c.proposed_relation_id === 'RO:0002610' || c.proposed_relation_directed === false
        const arrow = symmetric ? '↔' : '→'
        const rawDomain = item.paper_domain || c.paper_domain
        const fcnFields = fcnEntries(c.fcn_claim, item.paper_domain_label || rawDomain)
        const filledCount = countFilledFcn(fcnFields)
        const normalizedText = String(c.fcn_claim?.claim_normalized || '').trim()
        const conditionText = String(c.fcn_claim?.claim_condition || '').trim()
        const tripleNode = observation
          ? `${c.subject} · ${c.relation} ${c.object}`
          : <>{c.subject} {arrow} {c.relation} {arrow} {c.object}</>
        const warnings = c.extraction_warnings || []
        const qualifiers = Object.entries({
          ...(c.qualifiers || {}),
          ...(c.subject_context ? { subject_context: c.subject_context } : {}),
          ...(c.object_context ? { object_context: c.object_context } : {}),
        })
        return <article className="ontology-assertion" key={key}>
          <h3 className="claim-readable-heading">{normalizedText || tripleNode}</h3>
          {conditionText && <p className="claim-condition-line">{conditionText}</p>}
          {normalizedText && <p className="claim-ontology-triple">Ontology triple: {tripleNode}</p>}
          {warnings.length > 0 && <div className="ontology-warning" role="note">
            <strong>Extraction review: {c.extraction_review_status || 'held'}</strong>
            <ul>{warnings.map((w, i) => <li key={i}>{w.message || w.code}</li>)}</ul>
          </div>}
          <div className="ontology-table-scroll"><table><thead><tr><th>Role</th><th>Source expression</th><th>Ontology mapping</th><th>Decision</th></tr></thead>
            <tbody>{['subject', 'object'].map(role => <tr key={role}>
              <td>{role}</td>
              <td>{c[role]}{c[role + '_context'] && <p className="muted">Context: {c[role + '_context']}</p>}</td>
              <td><span className="muted">Awaiting grounding</span></td>
              <td><span className="muted">extracted</span></td>
            </tr>)}</tbody>
          </table></div>
          <div className="claim-disclosure-group">
            {fcnFields.length > 0 && (
              <details className="compact-disclosure">
                <summary>FCN claim grammar ({filledCount}/11 filled)</summary>
                <dl className="claim-qualifiers" aria-label="FCN structured claim">{fcnFields.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v ? String(v) : <span className="muted">None</span>}</dd></div>)}</dl>
              </details>
            )}
            <details className="compact-disclosure">
              <summary>Source evidence &amp; details</summary>
              <div style={{ marginTop: 10 }}>
                <p className="muted" style={{ margin: '0 0 8px', fontSize: 12 }}><strong>Document:</strong> {item.document_key} {(() => {
                  const pdfUrl = getPdfUrl(pdf, c.source_page || 1)
                  return pdfUrl ? <>· <a href={pdfUrl} target="_blank" rel="noreferrer">Open source PDF</a></> : null
                })()} · page {c.source_page ?? 'not recorded'}</p>
                <p style={{ margin: '0 0 8px', fontSize: 13 }}><strong>Source claim:</strong> {c.fcn_claim?.claim_text || `${c.subject} ${arrow} ${c.relation} ${arrow} ${c.object}`}</p>
                {c.relation_trigger && <p style={{ margin: '0 0 8px' }}><strong>Source wording</strong>{' '}<q>{c.relation_trigger}</q></p>}
                {c.source_evidence_span && <blockquote>{c.source_evidence_span}</blockquote>}
                {!!c.source_references?.length && <div style={{ margin: '8px 0', fontSize: 12 }}><strong>Attached citations:</strong> <ul>{c.source_references.map((ref, i) => <li key={i}>{ref.raw || ref.raw_reference || ref.title || JSON.stringify(ref)}</li>)}</ul></div>}
                {qualifiers.length > 0 && (
                  <dl className="claim-qualifiers">{qualifiers.map(([k, v]) => <div key={k}><dt>{k.replaceAll('_', ' ')}</dt><dd>{String(v)}</dd></div>)}</dl>
                )}
              </div>
            </details>
          </div>
        </article>
      })}
      <Pagination {...extracted.data} onChange={setExtractedOffset} />
    </div>}
    {canonicalClaims.map(claim => {
      const rep = claim.representative_claim || {}
      const bindings = claim.bindings || {}
      const observation = rep.measured_comparison
      const predicate = bindings.relation || {}
      const symmetric = Boolean(claim.symmetric || claim.predicate_alias === 'P5' || predicate.iri?.endsWith('RO_0002610'))
      const arrow = symmetric ? '↔' : '→'
      const roles = observation || predicate.fixed_from_extraction === true ? ['subject', 'object'] : ['subject', 'relation', 'object']
      const fcn = rep.fcn_claim
      const normalizedText = String(fcn?.claim_normalized || '').trim()
      const conditionText = String(fcn?.claim_condition || '').trim()
      const tripleNode = observation
        ? `${claim.subject_label} · ${claim.relation_label} ${claim.object_label}`
        : <>{claim.subject_label} {arrow} {claim.relation_label} {arrow} {claim.object_label}</>
      const evidenceList = claim.evidence || []
      const showMixed = claim.evidence_stance === 'mixed' || claim.evidence_stance === 'opposing_exists'
      return <article className="ontology-assertion" key={claim.canonical_id}>
        <h3 className="claim-readable-heading">{normalizedText || tripleNode}</h3>
        {conditionText && <p className="claim-condition-line">{conditionText}</p>}
        {normalizedText && <p className="claim-ontology-triple">Ontology triple: {tripleNode}</p>}
        {showMixed && (
          <div className="claim-meta-strip">
            <span className="meta-pill meta-pill-warn">
              {claim.stance_note || (claim.evidence_stance === 'mixed' ? 'Mixed directions reported across studies' : 'Opposing direction reported')}
            </span>
          </div>
        )}
        <div className="ontology-table-scroll"><table><thead><tr><th>Role</th><th>Source expression</th><th>Ontology mapping</th><th>Decision</th></tr></thead>
          <tbody>{roles.map(role => {
            const b = bindings[role] || {}
            return <tr key={role}><td>{role}</td><td>{rep[role] || (role === 'subject' ? claim.subject_label : role === 'object' ? claim.object_label : claim.relation_label)}</td>
              <td>{b.iri ? (() => {
                const url = getTermUrl(b.iri)
                return url ? (
                  <a
                    href={url}
                    target="_blank"
                    rel="noreferrer"
                    className="term-link"
                    style={{ color: '#000000', fontWeight: 600, textDecoration: 'underline' }}
                  >
                    {b.label}
                  </a>
                ) : (
                  <button type="button" className="term-link" onClick={() => onTerm?.(b.iri)}>
                    {b.label}
                  </button>
                )
              })() : 'Unresolved'}</td>
              <td>{b.mapping || 'unresolved'}{role !== 'relation' && b.denotation ? <> · {b.denotation}</> : null}</td>
            </tr>
          })}</tbody></table></div>
        <div className="claim-disclosure-group">
          <details className="compact-disclosure">
            <summary>
              Paper evidence ({evidenceList.length} {evidenceList.length === 1 ? 'mention' : 'mentions'} · {claim.paper_count} {claim.paper_count === 1 ? 'paper' : 'papers'})
            </summary>
            <div className="evidence-list">
              {evidenceList.map((ev, idx) => {
                const pdf = pdfs.find(p => p.title === ev.document_key)
                const pdfUrl = getPdfUrl(pdf, ev.source_page || 1)
                const evFcn = ev.fcn_claim
                const evDomain = ev.paper_domain
                const evFcnFields = fcnEntries(evFcn, evDomain)
                const evFilled = countFilledFcn(evFcnFields)
                const evClaimLine = String(evFcn?.claim_normalized || '').trim() || `${ev.subject} ${arrow} ${ev.relation} ${arrow} ${ev.object}`
                return <div className="evidence-item" key={`${ev.document_key}-${ev.candidate_id || idx}`}>
                  <p className="muted" style={{ margin: '0 0 6px', fontSize: 12 }}>
                    <strong>{ev.document_key}</strong>
                    {pdfUrl ? <> · <a href={pdfUrl} target="_blank" rel="noreferrer">Open source PDF</a></> : null}
                    {' · '}page {ev.source_page ?? 'not recorded'}
                    {ev.direction && ev.direction !== 'neutral' ? ` · ${ev.direction}` : ''}
                  </p>
                  <p style={{ margin: '0 0 6px', fontSize: 13 }}>
                    <strong>Claim:</strong> {evClaimLine}
                  </p>
                  <p style={{ margin: '0 0 6px', fontSize: 12.5 }}>
                    <strong>Source wording:</strong> {ev.subject} {arrow} {ev.relation_trigger || ev.relation} {arrow} {ev.object}
                  </p>
                  {ev.quote && <blockquote>{ev.quote}</blockquote>}
                  {evFcnFields.length > 0 && evFilled > 0 && (
                    <details className="compact-disclosure">
                      <summary>FCN claim grammar ({evFilled}/11 filled)</summary>
                      <dl className="claim-qualifiers" aria-label="FCN structured claim">{evFcnFields.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v ? String(v) : <span className="muted">None</span>}</dd></div>)}</dl>
                    </details>
                  )}
                  <ExtractionReview row={{ ...ev, scope: ev.scope || 'in_scope' }} pdf={pdf} disabled={data.data?.stale} canReview={canReview} onRefresh={onRefresh} />
                  <MappingConsistency row={ev} />
                </div>
              })}
            </div>
          </details>
          {['subject', 'object'].some(role => hasBindingDetails(bindings[role])) && (
            <details className="compact-disclosure">
              <summary>Details</summary>
              <div style={{ marginTop: 10 }}>
                {['subject', 'object'].map(role => {
                  const b = bindings[role]
                  if (!hasBindingDetails(b)) return null
                  return (
                    <EntityCardDetails
                      key={role}
                      title={`${role} details`}
                      prefLabel={b.skos_pref_label}
                      altLabels={b.skos_alt_labels}
                      hiddenLabels={b.skos_hidden_labels}
                      entityCard={b.entity_card}
                    />
                  )
                })}
              </div>
            </details>
          )}
        </div>
      </article>
    })}
    {!isGroupedResponse && data.data?.assertions.map(row => {
      const pdf = pdfs.find(p => p.title === row.document_key)
      const key = row.document_key + row.candidate_id
      const observation = row.original_claim.measured_comparison
      const predicate = row.bindings.relation
      const fixed = predicate.fixed_from_extraction === true
      const symmetric = row.original_claim.predicate_alias === 'P5' || row.original_claim.proposed_relation_id === 'RO:0002610' || row.original_claim.proposed_relation_directed === false
      const arrow = symmetric ? '↔' : '→'
      const roles = observation || fixed ? ['subject', 'object'] : ['subject', 'relation', 'object']
      const rawDomain = row.original_claim?.paper_domain
      const fcn = row.original_claim?.fcn_claim
      const fcnFields = fcnEntries(fcn, rawDomain)
      const filledCount = countFilledFcn(fcnFields)
      const normalizedText = String(fcn?.claim_normalized || '').trim()
      const conditionText = String(fcn?.claim_condition || '').trim()
      const tripleNode = observation
        ? `${row.original_claim.subject} · ${row.original_claim.relation} ${row.original_claim.object}`
        : <>{row.original_claim.subject} {arrow} {row.original_claim.relation} {arrow} {row.original_claim.object}</>
      return <article className="ontology-assertion" key={key}>
        <h3 className="claim-readable-heading">{normalizedText || tripleNode}</h3>
        {conditionText && <p className="claim-condition-line">{conditionText}</p>}
        {normalizedText && <p className="claim-ontology-triple">Ontology triple: {tripleNode}</p>}
        {row.comparison_assessment && <p><strong>Measured comparison</strong> · {row.comparison_assessment.direction?.replaceAll('_', ' ')}
          {' · '}{row.comparison_assessment.statistical_significance?.replaceAll('_', ' ')}
          {' · '}{row.comparison_assessment.complete ? 'Complete observation' : 'Requires review'}</p>}
        <ExtractionReview row={row} pdf={pdf} disabled={data.data?.stale} canReview={canReview} onRefresh={onRefresh} />
        <MappingConsistency row={row} />
        {fixed && !observation && predicate.admission_reason && <p className="muted">{predicate.admission_reason}</p>}
        <div className="ontology-table-scroll"><table><thead><tr><th>Role</th><th>Source expression</th><th>Ontology mapping</th><th>Decision</th></tr></thead>
          <tbody>{roles.map(role => {
            const b = row.bindings[role] || {}
            return <tr key={role}><td>{role}</td><td>{row.original_claim[role]}{row.original_claim[role + '_context'] && <p className="muted">Context: {row.original_claim[role + '_context']}</p>}</td>
              <td>{b.iri ? (() => {
                const url = getTermUrl(b.iri)
                return url ? (
                  <a
                    href={url}
                    target="_blank"
                    rel="noreferrer"
                    className="term-link"
                    style={{ color: '#000000', fontWeight: 600, textDecoration: 'underline' }}
                  >
                    {b.label}
                  </a>
                ) : (
                  <button type="button" className="term-link" onClick={() => onTerm?.(b.iri)}>
                    {b.label}
                  </button>
                )
              })() : 'Unresolved'}</td>
              <td>{b.mapping}{role !== 'relation' && <> · {b.denotation}</>}
                {b.admission_reason && <p className="muted">{b.admission_reason}</p>}</td>
            </tr>
          })}</tbody></table></div>
        <div className="claim-disclosure-group">
          {fcnFields.length > 0 && (
            <details className="compact-disclosure">
              <summary>FCN claim grammar ({filledCount}/11 filled)</summary>
              <dl className="claim-qualifiers" aria-label="FCN structured claim">{fcnFields.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v ? String(v) : <span className="muted">None</span>}</dd></div>)}</dl>
            </details>
          )}
          <details className="compact-disclosure">
            <summary>Details</summary>
            <div style={{ marginTop: 10 }}>
              <p className="muted" style={{ margin: '0 0 8px', fontSize: 12 }}><strong>Document:</strong> {row.document_key} {(() => {
                const pdfUrl = getPdfUrl(pdf, row.original_claim.source_page || 1)
                return pdfUrl ? <>· <a href={pdfUrl} target="_blank" rel="noreferrer">Open source PDF</a></> : null
              })()} · page {row.original_claim.source_page ?? 'not recorded'}</p>
              <p style={{ margin: '0 0 8px', fontSize: 13 }}><strong>Source claim:</strong> {fcn?.claim_text || row.original_claim.claim_text || `${row.original_claim.subject} ${arrow} ${row.original_claim.relation} ${arrow} ${row.original_claim.object}`}</p>
              {row.original_claim.relation_trigger && <p style={{ margin: '0 0 8px' }}><strong>Source wording</strong>{' '}<q>{row.original_claim.relation_trigger}</q></p>}
              {row.original_claim.source_evidence_span && <blockquote>{row.original_claim.source_evidence_span}</blockquote>}
              {!!row.original_claim.source_references?.length && <div style={{ margin: '8px 0', fontSize: 12 }}><strong>Attached citations:</strong> <ul>{row.original_claim.source_references.map((ref, i) => <li key={i}>{ref.raw || ref.raw_reference || ref.title || JSON.stringify(ref)}</li>)}</ul></div>}
              {Object.keys(row.original_claim.qualifiers || {}).length > 0 && (
                <dl className="claim-qualifiers">{Object.entries(row.original_claim.qualifiers).map(([k, v]) => <div key={k}><dt>{k.replaceAll('_', ' ')}</dt><dd>{String(v)}</dd></div>)}</dl>
              )}
              <div style={{ margin: '10px 0 6px', fontSize: 12.5 }}>
                {roles.map(role => (
                  <p key={role} style={{ margin: '4px 0' }}>
                    <strong>{role} mapping:</strong> {row.bindings[role].reason}
                    {row.bindings[role].consistency_adjustment && <span className="muted">
                      {' '}Original model decision ({row.bindings[role].consistency_adjustment.original_mapping}).
                      {' '}{row.bindings[role].consistency_adjustment.original_reason}
                    </span>}
                  </p>
                ))}
              </div>
              {['subject', 'object'].map(role => {
                const b = row.bindings[role]
                if (!hasBindingDetails(b)) return null
                return (
                  <EntityCardDetails
                    key={role}
                    title={`${role} details`}
                    prefLabel={b.skos_pref_label}
                    altLabels={b.skos_alt_labels}
                    hiddenLabels={b.skos_hidden_labels}
                    entityCard={b.entity_card}
                  />
                )
              })}
              <DefinitionContext contexts={row.source_definition_context} />
              {!!row.review_history?.length && <div style={{ margin: '8px 0 0', fontSize: 12 }}><strong>Review history:</strong> {row.review_history.map((h, i) => <p key={i} className="muted" style={{ margin: '3px 0' }}>{h.at} · {h.role} · {h.note}</p>)}</div>}
            </div>
          </details>
        </div>
      </article>
    })}
    {data.data && !totalGrounded && !totalExtracted && <p>No matching grounded assertions or extracted claims. Run extraction or ground saved claims from Runs.</p>}
    {data.data && <Pagination {...data.data} onChange={setOffset} />}
  </section>
}
