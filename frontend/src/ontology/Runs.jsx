import { useEffect, useRef, useState } from 'react'
import { request } from '../lib/api.js'
import { watchJob } from '../lib/jobPolling.js'
import { defaultThinking } from '../lib/thinking.js'
import { activityStage, activityStageLabel, filterActivity } from '../lib/activity.js'
import { useData, getPdfUrl, Notice } from './useData.jsx'

const domainLabels = {
  indian_soil_agronomy: 'Indian Soil & Crop Agronomy',
  potato_composition_processing: 'Indian Food Composition & Processing',
  potato_human_health: 'Indian Diet & Human Health',
}

const activeStatuses = ['queued', 'running', 'stopping']
const statusText = status => (status || 'not_started').replaceAll('_', ' ')

function ActivityLog({ logs, loading, error, active }) {
  const [stage, setStage] = useState('all')
  const [severity, setSeverity] = useState('all')
  const [showAll, setShowAll] = useState(false)
  const stages = [...new Set(logs.map(activityStage))]
  const filtered = filterActivity(logs, stage, severity)
  const visible = showAll ? filtered : filtered.slice(-150)
  return <section className="ontology-run-activity" aria-label="Activity logs">
    <div className="ontology-section-heading"><h3>Activity logs</h3><span className="muted">{active ? 'Live updates' : 'Saved activity'} · {logs.length} entries</span></div>
    <div className="ontology-log-filters">
      <label>Stage<select value={stage} onChange={e => setStage(e.target.value)}><option value="all">All stages</option>
        {stages.map(key => <option key={key} value={key}>{activityStageLabel(key)}</option>)}</select></label>
      <label>Messages<select value={severity} onChange={e => setSeverity(e.target.value)}><option value="all">All messages</option><option value="issues">Warnings and errors</option></select></label>
    </div>
    <Notice loading={loading && !logs.length} error={error} />
    {visible.length ? <ol className="ontology-activity" aria-live="off">{visible.map((entry, i) => <li key={i} className={entry.level === 'error' ? 'ontology-error' : entry.level === 'warning' ? 'ontology-warning' : ''}>
      <div className="ontology-log-meta"><time>{entry.at ? new Date(entry.at).toLocaleTimeString() : ''}</time><span>{activityStageLabel(activityStage(entry))}</span><span>{entry.level || 'info'}</span></div>
      <div>{entry.message}</div></li>)}</ol> : !loading && <p className="muted">{logs.length ? 'No messages match these filters.' : active ? 'Waiting for the first activity message…' : 'No activity recorded for this paper yet.'}</p>}
    {!showAll && filtered.length > 150 && <button onClick={() => setShowAll(true)}>Show all {filtered.length} matching messages</button>}
  </section>
}

function PaperRun({ paper, health, onRefresh, blocked, onBusyChange, options, setOptions }) {
  const discoveredJobId = paper.active_job_id || paper.latest_job_id || null
  const [jobId, setJobId] = useState(discoveredJobId)
  const [job, setJob] = useState(null)
  const [actionError, setActionError] = useState('')
  const [monitorError, setMonitorError] = useState('')
  const [jobMissing, setJobMissing] = useState(false)
  const extractedCount = paper.summary?.extracted ?? 0
  const [logRevision, setLogRevision] = useState(0)
  const refresh = useRef(onRefresh)
  const mounted = useRef(true)
  refresh.current = onRefresh
  const savedLogs = useData(`/pdfs/${paper.id}/logs`, logRevision)
  const currentJob = job?.id === jobId ? job : null
  const active = !jobMissing && activeStatuses.includes(currentJob?.status || paper.status)
  const canExecute = health?.capabilities?.execute === true
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => { if (discoveredJobId) setJobId(discoveredJobId) }, [discoveredJobId])
  useEffect(() => {
    setMonitorError(''); setJobMissing(false)
    if (!jobId) return
    return watchJob({ fetchJob: () => request(`/jobs/${jobId}`),
      onJob: current => {
        setJob(current); setMonitorError('')
        if (!activeStatuses.includes(current.status)) {
          setLogRevision(n => n + 1)
          refresh.current()
        }
      },
      onMissing: () => {
        setJobMissing(true)
        setMonitorError('The live job is unavailable. Saved logs and claims are still available. Resume saved run or start a new run when no pipeline is active.')
        setLogRevision(n => n + 1)
        refresh.current()
      },
      onError: e => setMonitorError(e.message), intervalMs: 3000 })
  }, [jobId])
  async function run(action) {
    if (!canExecute || blocked || active) return
    onBusyChange(true); setActionError('')
    try {
      let body = action === 'ground-claims' ? { thinking: options.thinking } : options
      if (action === 'resume') {
        const recovery = await request(`/pdfs/${paper.id}/recovery`)
        if (!recovery.can_continue) throw new Error(recovery.reason || 'No compatible checkpoint is available')
        body = { ...recovery.options, thinking: { ...options.thinking, extraction: recovery.options?.thinking?.extraction ?? options.thinking.extraction } }
      }
      const started = await request(`/pdfs/${paper.id}/${action}`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
      if (mounted.current) {
        setJob(started); setJobId(started.id); setJobMissing(false); setMonitorError('')
      }
      refresh.current()
    } catch (e) { if (mounted.current) setActionError(e.message) } finally { onBusyChange(false) }
  }
  async function stop() {
    try {
      const result = await request(`/jobs/${jobId}/stop`, { method: 'POST' })
      if (mounted.current) setJob(result)
    } catch (e) { if (mounted.current) setActionError(e.message) }
  }
  const logs = currentJob?.logs ?? savedLogs.data ?? []
  const manualGrounding = health?.pipeline?.manual_grounding
  const groundingAvailable = manualGrounding?.enabled === true
  const compatibleVersions = manualGrounding?.compatible_extraction_versions || [manualGrounding?.extraction_contract_version]
  const extractionReady = paper.summary?.extraction_coverage?.complete === true && paper.summary?.ready_to_inspect > 0 &&
    compatibleVersions.includes(paper.summary.extraction_contract_version)
  const activeDomain = paper.summary?.paper_domain || paper.document_scope?.paper_domain
  return <div className="ontology-run-detail">
    <div className="ontology-section-heading"><h3>{paper.title || paper.name}</h3><span className="ontology-run-status">status: {statusText(currentJob?.status || paper.status)}{activeDomain ? ` · domain: ${domainLabels[activeDomain] || activeDomain}` : ''}{extractedCount > 0 ? ` · ${extractedCount} extracted claims (view in Mapping review)` : ''}</span></div>
    {(() => {
      const pdfUrl = getPdfUrl(paper)
      return pdfUrl ? <p><a href={pdfUrl} target="_blank" rel="noreferrer">Open source PDF</a></p> : null
    })()}
    {canExecute && <div className="ontology-run-actions">
      {groundingAvailable && <button className="primary" disabled={blocked || active || !health?.model_ready || manualGrounding?.ready === false}
        onClick={() => run('run-full')}>Run full</button>}
      <button className={groundingAvailable ? '' : 'primary'} disabled={blocked || active || !health?.model_ready} onClick={() => run('run')}>Run pipeline</button>
      {groundingAvailable && <button disabled={blocked || active || !extractionReady || manualGrounding?.ready === false}
        onClick={() => run('ground-claims')}>Ground saved claims</button>}
      <button disabled={blocked || active} onClick={() => run('resume')}>Resume saved run</button>
      {active && jobId && <button disabled={currentJob?.status === 'stopping'} onClick={stop}>Stop pipeline</button>}
    </div>}
    {canExecute && !health?.model_ready && <p className="ontology-warning">One or more active models are unavailable. Browsing and saved activity remain available.</p>}
    {canExecute && blocked && !active && <p className="muted">Another operation is active. You can continue browsing papers and their logs.</p>}
    {actionError && <p className="ontology-error" role="alert">{actionError}</p>}
    {monitorError && <p className="ontology-warning" role="alert">{monitorError}</p>}
    {currentJob?.error && <p className="ontology-error" role="alert">{currentJob.error}</p>}
    {canExecute && groundingAvailable && manualGrounding?.ready === false &&
      <p className="ontology-warning">The configured entity grounding model is unavailable.</p>}
    <ActivityLog logs={logs} loading={savedLogs.loading && !currentJob} error={savedLogs.error} active={active} />
    {canExecute && <details><summary>Extraction and model settings</summary>
      <div className="ontology-settings"><label>Paper domain<select value={options.paper_domain || 'auto'} onChange={e => setOptions({ ...options, paper_domain: e.target.value })}><option value="auto">Auto-detect</option><option value="indian_soil_agronomy">Indian Soil &amp; Crop Agronomy</option><option value="potato_composition_processing">Indian Food Composition &amp; Processing</option><option value="potato_human_health">Indian Diet &amp; Human Health</option></select></label>
        <label>PDF pages (0 = all)<input type="number" min="0" max="1000" value={options.max_pages} onChange={e => setOptions({ ...options, max_pages: Number(e.target.value) })} /></label>
        <label>Target size (words)<input type="number" min="200" max="2000" value={options.extraction_target_words} onChange={e => setOptions({ ...options, extraction_target_words: Number(e.target.value) })} /></label>
        <label>Extraction mode<select value={options.extraction_mode} onChange={e => setOptions({ ...options, extraction_mode: e.target.value })}><option value="target_context">Target / context</option><option value="whole_packet">Whole packet</option></select></label>
        <label>Generation budget<input type="number" min="8192" max="50000" step="1" value={options.extraction_generation_budget} onChange={e => setOptions({ ...options, extraction_generation_budget: Number(e.target.value) })} /></label>
        <label>Claims per call (0 = uncapped)<input type="number" min="0" max="8" value={options.claims_per_packet} onChange={e => setOptions({ ...options, claims_per_packet: Number(e.target.value) })} /></label>
      </div>
      {[['extraction', 'Claim extraction'], ...(groundingAvailable ? [['pathway_assembly', 'Ontology grounding (manual)']] : [])].map(([key, name]) => <div key={key} className="ontology-model-setting"><span>{name}: <code>{(key === 'pathway_assembly' ? manualGrounding?.model : null) || health?.pipeline?.task_models?.[key] || 'Unavailable'}</code></span>
        <label className="inline-check"><input type="checkbox" role="switch" checked={options.thinking[key]} onChange={e => setOptions({ ...options, thinking: { ...options.thinking, [key]: e.target.checked } })} />Thinking</label></div>)}
      <p className="muted">{groundingAvailable
        ? 'Thinking defaults to On for extraction and grounding. Run full runs both stages in one click; Run pipeline stops after extraction.'
        : 'Thinking defaults to On for bounded extraction. Run pipeline stops after extraction.'}</p>
      <p className="muted">Parallel extraction requests: {health?.pipeline?.extraction_concurrency ?? 2}.</p>
    </details>}
  </div>
}

export default function Runs({ pdfs, health, onRefresh, loading = false, error = '' }) {
  const [selected, setSelected] = useState(pdfs[0]?.id || '')
  const [selectedIds, setSelectedIds] = useState(() => new Set())
  const [batch, setBatch] = useState(() => health?.batch || null)
  const [batchError, setBatchError] = useState('')
  const [busy, setBusy] = useState(false)
  const [uploadError, setUploadError] = useState('')
  const [options, setOptions] = useState({ paper_domain: 'auto', max_pages: 0, claims_per_packet: 0, extraction_mode: 'target_context',
    extraction_target_words: 200, extraction_generation_budget: 50000, thinking: defaultThinking() })
  const refresh = useRef(onRefresh)
  const mounted = useRef(true)
  refresh.current = onRefresh
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  useEffect(() => {
    if (health?.batch) setBatch(prev => (!prev || prev.id !== health.batch.id || health.batch.updated_at !== prev.updated_at) ? health.batch : prev)
  }, [health?.batch])
  const batchActive = !!(batch && activeStatuses.includes(batch.status))
  const batchId = batch?.id || null
  useEffect(() => {
    if (!batchActive || !batchId) return
    let stopped = false
    let timer = null
    let lastJobId = batch?.current_job_id || null
    let lastDone = (batch?.items || []).filter(i => i.status === 'completed' || i.status === 'failed').length
    const poll = async () => {
      if (stopped) return
      try {
        const res = await request('/runs/batch')
        if (stopped || !mounted.current) return
        const next = res?.batch || null
        if (next) {
          setBatch(next)
          setBatchError('')
          const doneNow = (next.items || []).filter(i => i.status === 'completed' || i.status === 'failed').length
          if (next.current_job_id !== lastJobId || doneNow !== lastDone || !activeStatuses.includes(next.status)) {
            lastJobId = next.current_job_id
            lastDone = doneNow
            refresh.current()
          }
          if (!activeStatuses.includes(next.status)) return
        }
      } catch (e) {
        if (!stopped && mounted.current) setBatchError(e.message)
      }
      if (!stopped) timer = setTimeout(poll, 3000)
    }
    timer = setTimeout(poll, 3000)
    return () => { stopped = true; if (timer) clearTimeout(timer) }
  }, [batchActive, batchId])
  const paper = pdfs.find(p => p.id === selected) || pdfs[0]
  const canExecute = health?.capabilities?.execute === true
  const manualGrounding = health?.pipeline?.manual_grounding
  const groundingAvailable = manualGrounding?.enabled === true
  const blocked = busy || batchActive || pdfs.some(p => activeStatuses.includes(p.status))
  function togglePdf(id) {
    setSelectedIds(prev => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id); else next.add(id)
      return next
    })
  }
  function selectUnrun() {
    setSelectedIds(new Set(pdfs.filter(p => p.status === 'not_started' || p.status === 'failed' || p.status === 'stopped').map(p => p.id)))
  }
  function selectAllPdfs() {
    setSelectedIds(new Set(pdfs.map(p => p.id)))
  }
  async function startBatch(mode = 'full') {
    if (!canExecute || blocked || !selectedIds.size) return
    const orderedIds = pdfs.filter(p => selectedIds.has(p.id)).map(p => p.id)
    if (!orderedIds.length) return
    setBusy(true); setBatchError('')
    try {
      const started = await request('/runs/batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...options, pdf_ids: orderedIds, max_retries: 2, mode }),
      })
      if (mounted.current) {
        setBatch(started)
        if (started?.current_pdf_id) setSelected(started.current_pdf_id)
      }
      refresh.current()
    } catch (e) {
      if (mounted.current) setBatchError(e.message)
    } finally {
      setBusy(false)
    }
  }
  async function stopBatchRun() {
    try {
      const result = await request('/runs/batch/stop', { method: 'POST' })
      if (mounted.current && result?.status) setBatch(result)
    } catch (e) {
      if (mounted.current) setBatchError(e.message)
    }
  }
  async function upload(event) {
    const file = event.target.files?.[0]
    if (!file) return
    setBusy(true); setUploadError('')
    try {
      const body = new FormData(); body.append('file', file)
      const result = await request('/pdfs', { method: 'POST', body })
      setSelected(result.id); onRefresh()
    } catch (e) { setUploadError(e.message) } finally { setBusy(false) }
    event.target.value = ''
  }
  const batchItems = batch?.items || []
  const batchCompleted = batchItems.filter(i => i.status === 'completed').length
  const batchSkipped = batchItems.filter(i => i.status === 'skipped').length
  const batchFailed = batchItems.filter(i => i.status === 'failed').length
  const currentBatchItem = batchItems.find(i => i.pdf_id === batch?.current_pdf_id)
  return <section className="ontology-panel ontology-runs"><div className="ontology-section-heading"><h2>PDF runs</h2><button onClick={onRefresh} disabled={loading}>Refresh papers</button></div>
    <Notice loading={loading && !pdfs.length} error={error || uploadError || batchError} />
    {canExecute && batch && <div className="ontology-batch-banner" role="region" aria-label="Batch run status">
      <div className="ontology-section-heading">
        <div>
          <strong>Batch {statusText(batch.status)}: {batchCompleted}/{batchItems.length} completed{batchSkipped ? ` · ${batchSkipped} skipped` : ''}{batchFailed ? ` · ${batchFailed} failed` : ''}</strong>
          <span className="muted">{batch.mode === 'ground_only' ? ' · Reground only' : ''} · Auto-retry up to {batch.max_retries ?? 2}× per PDF</span>
          {currentBatchItem && <div className="muted">Active: {currentBatchItem.title || currentBatchItem.name} (attempt {currentBatchItem.attempts}/{currentBatchItem.max_attempts}) · <button type="button" className="term-link" onClick={() => setSelected(currentBatchItem.pdf_id)}>View logs</button></div>}
        </div>
        {batchActive
          ? <button disabled={batch.status === 'stopping'} onClick={stopBatchRun}>Stop batch</button>
          : <button onClick={() => setBatch(null)}>Dismiss</button>}
      </div>
      {batchItems.length > 0 && <details>
        <summary>Batch queue ({batchItems.length} PDFs)</summary>
        <ul className="ontology-batch-list">
          {batchItems.map(item => <li key={item.pdf_id}>
            <button type="button" className="term-link" onClick={() => setSelected(item.pdf_id)}>{item.title || item.name}</button>
            <span className="muted"> · {item.status}{item.attempts > 0 ? ` (attempt ${item.attempts}/${item.max_attempts})` : ''}</span>
            {item.error && <span className="ontology-error"> — {item.error}</span>}
          </li>)}
        </ul>
      </details>}
    </div>}
    {canExecute && <details><summary>Add a source PDF</summary><input type="file" accept="application/pdf" disabled={blocked} onChange={upload} /></details>}
    <div className="ontology-runs-layout"><aside className="ontology-paper-list" aria-label="All papers"><h3>All papers ({pdfs.length})</h3>
      {canExecute && pdfs.length > 0 && <div className="ontology-batch-controls">
        <div className="ontology-batch-select-actions">
          <button type="button" disabled={blocked} onClick={selectUnrun}>Select unrun</button>
          <button type="button" disabled={blocked} onClick={selectAllPdfs}>Select all</button>
          {selectedIds.size > 0 && <button type="button" disabled={blocked} onClick={() => setSelectedIds(new Set())}>Clear</button>}
        </div>
        <button type="button" className="primary" disabled={!selectedIds.size || blocked || !health?.model_ready || (groundingAvailable && manualGrounding?.ready === false)}
          onClick={() => startBatch('full')}>Run selected full ({selectedIds.size})</button>
        {groundingAvailable && <button type="button" disabled={!selectedIds.size || blocked || !health?.model_ready || manualGrounding?.ready === false}
          onClick={() => startBatch('ground_only')}>Reground selected ({selectedIds.size})</button>}
      </div>}
      {pdfs.map(p => canExecute ? <div key={p.id} className="ontology-paper-row">
        <input type="checkbox" aria-label={`Select ${p.title || p.name}`} checked={selectedIds.has(p.id)} disabled={blocked} onChange={() => togglePdf(p.id)} />
        <button className={`ontology-paper ${paper?.id === p.id ? 'selected' : ''}`} aria-pressed={paper?.id === p.id} onClick={() => setSelected(p.id)}>
          <span className="ontology-paper-title">{p.title || p.name}</span><span className="ontology-run-status">({statusText(p.status)}{p.summary?.extracted > 0 ? ` · ${p.summary.extracted} claims` : ''})</span></button>
      </div> : <button key={p.id} className={`ontology-paper ${paper?.id === p.id ? 'selected' : ''}`} aria-pressed={paper?.id === p.id} onClick={() => setSelected(p.id)}>
        <span className="ontology-paper-title">{p.title || p.name}</span><span className="ontology-run-status">({statusText(p.status)}{p.summary?.extracted > 0 ? ` · ${p.summary.extracted} claims` : ''})</span></button>)}
      {!loading && !pdfs.length && <p className="muted">No papers found. Add a source PDF to begin.</p>}</aside>
      {paper ? <PaperRun key={paper.id} paper={paper} health={health} onRefresh={onRefresh} blocked={blocked} onBusyChange={setBusy}
        options={options} setOptions={setOptions} />
        : <div className="ontology-run-detail"><p className="muted">Select a paper to view its run controls and activity logs.</p></div>}
    </div>
  </section>
}
