"""Runs routes, with application state injected for shared jobs and saved views."""

from __future__ import annotations
from fastapi import APIRouter
from backend.api.contracts import BatchRunOptions, GroundingOptions, RunOptions, SourceReviewOptions
import threading
import time
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from fastapi import HTTPException
from backend.shared.storage import read_jsonl, utc_now
from backend.shared.activity import display_error
from backend.shared.jobs import ACTIVE_STATUSES, read_job
from backend.shared.cancellation import CancellationToken
from backend.config.pipeline import VALIDATION_STAGES_PAUSED, PAUSED_MESSAGE, active_task_models
from backend.config.pipeline import ONTOLOGY_GROUNDING_PAUSED, GROUNDING_PAUSED_MESSAGE
from backend.config.pipeline import MANUAL_GROUNDING_ENABLED
from backend.pipelines.pathways import saved_grounding_claims


class RunsRoutes:
    def __init__(self, workspace):
        self.workspace = workspace

    def start_run(self, pdf_id: str, options: RunOptions) -> dict[str, Any]:
        return self.workspace._start_document_run(pdf_id, options)

    def start_run_full(self, pdf_id: str, options: RunOptions) -> dict[str, Any]:
        return self.workspace._start_document_run(pdf_id, options, full=True)

    def resume_run(self, pdf_id: str, options: RunOptions) -> dict[str, Any]:
        return self.workspace._start_document_run(pdf_id, options, resume=True)

    def redo_external_validation(self, pdf_id: str, options: RunOptions) -> dict[str, Any]:
        raise HTTPException(status_code=409, detail=PAUSED_MESSAGE)

    def recovery_options(self, pdf_id: str) -> dict[str, Any]:
        """Check saved progress for a user choice; never queue work from this GET."""
        pdf = self.workspace._pdf_path(pdf_id)
        output = self.workspace._output_dir(pdf)
        state = self.workspace._read_json(output / 'run_state.json', {})
        state = state if isinstance(state, dict) else {}
        saved = state.get('options') or {}
        saved = saved if isinstance(saved, dict) else {}
        options = {key: value for key, value in saved.items() if key in RunOptions.model_fields}
        if 'articles_per_claim' in saved and 'articles_per_pathway' not in options:
            options['articles_per_pathway'] = saved['articles_per_claim']
        reason, can_continue = None, False
        try:
            checkpoint = self.workspace.read_metadata(output) or {}
            options.update(self.workspace._saved_extraction_options(output))
            for key in ('max_pages', 'claims_per_packet'):
                if checkpoint.get(key) is not None:
                    options[key] = checkpoint[key]
            # Historical runs may predate saved options and checkpoint metadata.
            if not checkpoint and 'max_pages' not in options:
                quality = self.workspace._read_json(output / 'pdf_quality.json', {})
                selected, total = quality.get('selected_pages'), quality.get('total_pages')
                if isinstance(selected, int) and isinstance(total, int) and selected < total:
                    options['max_pages'] = selected
            restored_options = RunOptions(**options)
            options = restored_options.model_dump()
            with self.workspace._lock:
                active = self.workspace._batch_active() or any(
                    job.get('pdf_id') == pdf_id and job.get('status') in ACTIVE_STATUSES
                    for job in self.workspace._jobs.values()
                )
            if active:
                reason = 'This paper already has an active run.'
            else:
                meta = self.workspace.resume_metadata(output, pdf, replace(self.workspace.Settings(), thinking=restored_options.thinking.model_dump()), restored_options.max_pages,
                                restored_options.claims_per_packet, extraction_mode=restored_options.extraction_mode,
                                target_words=restored_options.extraction_target_words)
                can_continue = True
                if meta and meta.get('partial_extraction'):
                    reason = f"Saved extraction progress available: {meta.get('completed_targets', 0)} of {meta.get('total_targets', '?')} targets completed. Resume will continue remaining targets."
                elif (output / 'source_validation.jsonl').is_file() and (output / 'candidates.jsonl').is_file():
                    source_rows = self.workspace.read_jsonl(output / 'source_validation.jsonl')
                    cands = self.workspace.read_jsonl(output / 'candidates.jsonl')
                    if len(source_rows) < len(cands):
                        reason = f"Saved source validation progress available: {len(source_rows)} of {len(cands)} claims verified. Resume will continue remaining claims."
                if not reason and (output.parent / '.neighbor_validation').exists():
                    from backend.stages.neighbor_validation.records import assessment_view
                    view = assessment_view(output.parent, output.name)
                    completed_count = sum(v for k, v in view['counts'].items() if k not in (None, 'queued', 'in_progress', 'stale'))
                    if completed_count > 0:
                        reason = f"Saved pathway validation progress available: {completed_count} neighbor pairs verified. Resume will continue remaining connections."
        except (ValueError, OSError) as exc:
            reason = str(exc)
        if can_continue and VALIDATION_STAGES_PAUSED:
            reason = (GROUNDING_PAUSED_MESSAGE if ONTOLOGY_GROUNDING_PAUSED else
                      'Saved extraction can be resumed for ontology grounding. Later stages are paused.')
        return {'can_continue': can_continue, 'reason': reason, 'options': options,
                'job_id': state.get('id'), 'error': display_error(state.get('error')),
                'job_missing': not state.get('id') or (
                    state['id'] not in self.workspace._jobs and read_job(output, state['id']) is None),
                'interrupted': bool(state.get('interrupted')) or state.get('status') in ACTIVE_STATUSES}

    def _saved_extraction_options(self, output: Path) -> dict[str, Any]:
        metadata = self.workspace.read_metadata(output) or self.workspace._read_json(output / 'summary.json', {}) or {}
        defaults = self.workspace.Settings()
        # Runs predating thinking metadata used On. Preserve their extraction mode
        # on recovery rather than applying the current per-stage defaults.
        saved_thinking = metadata.get('thinking') or ({task: True for task in defaults.task_models} if metadata else defaults.task_thinking)
        restored = {'thinking': saved_thinking, 'extraction_mode': metadata.get('extraction_mode', 'whole_packet'),
                'neighbor_max_pairs': metadata.get('neighbor_max_pairs', metadata.get('pathway_max_paths',defaults.neighbor_max_pairs)),
                'extraction_target_words': metadata.get('extraction_target_words') or defaults.extraction_target_words,
                'extraction_generation_budget': metadata.get('extraction_generation_budget') or defaults.extraction_min_output_budget}
        for key in ('max_pages', 'claims_per_packet', 'paper_domain'):
            if metadata.get(key) is not None:
                restored[key] = metadata[key]
        return restored

    def _check_models_ready(self) -> None:
        try:
            settings = self.workspace.Settings()
            available_models = set(self.workspace.OpenCodeClient(settings).health_check().get("models", []))
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"OpenCode is unavailable: {exc}") from exc
        missing = [f'{task}: {model}' for task, model in active_task_models(settings).items()
                   if model.split('#', 1)[0] not in available_models]
        if missing:
            raise HTTPException(status_code=400, detail=f"Required OpenCode model is unavailable: {', '.join(missing)}")

    def _start_document_run(self, pdf_id: str, options: RunOptions, resume: bool = False, *, redo_external=False,
                            full: bool = False, allow_batch: bool = False, spawn_thread: bool = True,
                            skip_health_check: bool = False) -> dict[str, Any]:
        if redo_external:
            raise HTTPException(status_code=409, detail=PAUSED_MESSAGE)
        if full and not MANUAL_GROUNDING_ENABLED:
            raise HTTPException(status_code=409, detail='Manual ontology grounding is paused.')
        pdf = self.workspace._pdf_path(pdf_id)
        if resume:
            try:
                # An omitted new option on a historical resume must not switch its
                # extraction policy to the new default or reinterpret saved work.
                restored = {key: value for key, value in self.workspace._saved_extraction_options(self.workspace._output_dir(pdf)).items()
                            if key not in options.model_fields_set}
                options = RunOptions(**{**options.model_dump(), **restored})
                metadata = self.workspace.resume_metadata(self.workspace._output_dir(pdf), pdf, replace(self.workspace.Settings(), thinking=options.thinking.model_dump()), options.max_pages, options.claims_per_packet,
                                extraction_mode=options.extraction_mode, target_words=options.extraction_target_words)
                if redo_external and not metadata.get('extraction_complete'):
                    raise ValueError('Complete extraction before redoing external validation')
            except (ValueError, OSError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not skip_health_check:
            self._check_models_ready()
        with self.workspace._lock:
            if (getattr(self.workspace, '_grounding_tester_tokens', {})
                    or getattr(self.workspace, '_single_stage_tokens', {})
                    or (not allow_batch and self.workspace._batch_active())
                    or any(job["status"] in ACTIVE_STATUSES for job in self.workspace._jobs.values())):
                raise HTTPException(status_code=409, detail="A pipeline is already running. Wait for it to finish.")
            job_id = uuid.uuid4().hex
            output_dir = self.workspace._output_dir(pdf)
            assessment_id = None
            if redo_external:
                assessment_id = job_id
            elif resume and not VALIDATION_STAGES_PAUSED:
                assessment_id = ((self.workspace._read_json(output_dir / 'run_state.json', {}) or {}).get('external_assessment_id')
                                 or (self.workspace.read_metadata(output_dir) or {}).get('external_assessment_id'))
            job = {"id": job_id, "pdf_id": pdf_id, "pdf_path": str(pdf), "status": "queued", "resume": resume,
                   **({'action': 'run_full'} if full else {}),
                   'redo_external_validation': redo_external, 'external_assessment_id': assessment_id,
                   "logs": read_jsonl(self.workspace._output_dir(pdf) / 'run_log.jsonl') if resume else [],
                   "options": options.model_dump(), "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                   "updated_at": None, "finished_at": None, "result": None, "error": None}
            output_dir.mkdir(parents=True, exist_ok=True)
            if not resume:
                from backend.shared.history import archive_run
                archive_run(output_dir)
            filenames = () if resume else ("summary.json", "document_scope.json", "graph.json", "source_graph.json", "audit_graph.json", "knowledge_graph.graphml", "reasoning_paths.json", "candidates.jsonl",
                             "extraction_rejections.jsonl", "schema_valid_candidates.jsonl", "semantic_validation.jsonl", "semantic_valid_candidates.jsonl",
                             "source_validation.jsonl", "source_entailed_candidates.jsonl",
                             "validation_runs.jsonl", "evaluation_sample.jsonl", "raw_triplets.txt", "llm_requests.jsonl", "extraction_packets.jsonl", "run_state.json", "claim_revisions.jsonl",
                             "pipeline_checkpoint.json", "query_translations.jsonl", "extraction_contexts.jsonl", "source_review_history.jsonl",
                             "pathway_coverage.json", "pathway_validation_summary.json", "external_validation_target.json")
            for filename in filenames:
                (output_dir / filename).unlink(missing_ok=True)
            log_path = output_dir / "run_log.jsonl"
            if not resume:
                log_path.write_text("", encoding="utf-8")
            self.workspace._jobs[job_id] = job
            self.workspace._persist_job(job_id)
        if resume and not VALIDATION_STAGES_PAUSED:
            try:
                self.workspace.refresh_saved_views(pdf, output_dir)
            except Exception:
                pass
        if spawn_thread:
            threading.Thread(target=self.workspace._worker, args=(job_id, options), daemon=True, name=f"pdf-run-{pdf_id}").start()
        return self.workspace._job_snapshot(job)

    def review_source(self, pdf_id: str, candidate_id: str, options: SourceReviewOptions) -> dict[str, Any]:
        raise HTTPException(status_code=409, detail=PAUSED_MESSAGE)

    def start_claim_action(self, pdf_id: str, candidate_id: str, action: str, options: RunOptions) -> dict[str, Any]:
        """Queue a deliberate, single-claim operation without clearing PDF artifacts."""
        if VALIDATION_STAGES_PAUSED:
            raise HTTPException(status_code=409, detail=PAUSED_MESSAGE)
        if action not in {'repair','reextract'}:
            raise HTTPException(status_code=410, detail='Individual-claim external validation is retired. Resume pathway validation instead.')
        pdf = self.workspace._pdf_path(pdf_id)
        output = self.workspace._output_dir(pdf)
        with self.workspace._lock:
            if (getattr(self.workspace, '_grounding_tester_tokens', {})
                    or getattr(self.workspace, '_single_stage_tokens', {})
                    or self.workspace._batch_active()
                    or any(job['status'] in ACTIVE_STATUSES for job in self.workspace._jobs.values())):
                raise HTTPException(status_code=409, detail='Wait for the current pipeline or claim action to finish')
            candidate = next((c for c in read_jsonl(output / 'candidates.jsonl') if c['candidate_id'] == candidate_id), None)
            if candidate is None:
                raise HTTPException(status_code=404, detail='Claim not found')
            validation = next((r for r in read_jsonl(output / 'validation_runs.jsonl') if r['candidate_id'] == candidate_id), None)
            if not self.workspace.repairable(candidate, validation):
                raise HTTPException(status_code=400, detail='Repair requires source review/correction or a verified external contradiction')
            job_id = uuid.uuid4().hex
            job = {'id': job_id, 'pdf_id': pdf_id, 'pdf_path': str(pdf), 'candidate_id': candidate_id,
                   'action': action, 'status': 'queued', 'logs': read_jsonl(output / 'run_log.jsonl'),
                   'options': options.model_dump(), 'started_at': datetime.now(timezone.utc).isoformat(timespec='seconds'),
                   'updated_at': None, 'finished_at': None, 'result': None, 'error': None}
            self.workspace._jobs[job_id] = job
            self.workspace._persist_job(job_id)
        threading.Thread(target=self.workspace._worker, args=(job_id, options), daemon=True, name=f'claim-{candidate_id}').start()
        return self.workspace._job_snapshot(job)

    def stop_job(self, job_id: str):
        with self.workspace._lock:
            job = self.workspace._jobs.get(job_id) or self.workspace._saved_job(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail='Job not found')
            if job.get('status') not in ACTIVE_STATUSES:
                return self.workspace._job_snapshot(job)
            if not job.get('stop_requested'):
                job.update(status='stopping', stop_requested=True)
                self.workspace._cancellations.setdefault(job_id, CancellationToken()).request()
                self.workspace._emit(job_id, 'info', 'Stop requested. Cancelling local model waits and waiting for active local operations to release. Saved checkpoints are preserved.')
            return self.workspace._job_snapshot(job)

    def job_status(self, job_id: str) -> dict[str, Any]:
        with self.workspace._lock:
            job = self.workspace._jobs.get(job_id) or self.workspace._saved_job(job_id)
            if job is None:
                raise HTTPException(status_code=404, detail="Job not found")
            return self.workspace._job_snapshot(job)

    def _start_grounding_job(self, pdf_id: str, options: GroundingOptions | None = None,
                             *, allow_batch: bool = False, spawn_thread: bool = True) -> dict[str, Any]:
        if not MANUAL_GROUNDING_ENABLED:
            raise HTTPException(status_code=409, detail='Manual ontology grounding is paused.')
        pdf = self.workspace._pdf_path(pdf_id)
        with self.workspace._lock:
            if (getattr(self.workspace, '_grounding_tester_tokens', {})
                    or getattr(self.workspace, '_single_stage_tokens', {})
                    or (not allow_batch and self.workspace._batch_active())
                    or any(job['status'] in ACTIVE_STATUSES for job in self.workspace._jobs.values())):
                raise HTTPException(status_code=409, detail='Wait for the current pipeline to finish')
            output = self.workspace._output_dir(pdf)
            options = options or GroundingOptions()
            try:
                saved_grounding_claims(output)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            job_id = uuid.uuid4().hex
            job = dict(id=job_id, pdf_id=pdf_id, pdf_path=str(pdf), status='queued', action='ground_claims',
                       logs=read_jsonl(self.workspace._output_dir(pdf) / 'run_log.jsonl'), options=options.model_dump(),
                       started_at=datetime.now(timezone.utc).isoformat(timespec='seconds'),
                       updated_at=None, finished_at=None, result=None, error=None)
            self.workspace._jobs[job_id] = job
            self.workspace._output_dir(pdf).mkdir(parents=True, exist_ok=True)
            self.workspace._persist_job(job_id)
        if spawn_thread:
            threading.Thread(target=self.workspace._worker, args=(job_id, options), daemon=True, name='manual-ontology-grounding').start()
        return self.workspace._job_snapshot(job)

    def start_grounding(self, pdf_id: str, options: GroundingOptions | None = None):
        return self._start_grounding_job(pdf_id, options)

    # Retain the historical route for existing clients; it performs grounding only.
    start_pathway_assembly = start_grounding

    def batch_status(self) -> dict[str, Any]:
        return {'active': self.workspace._batch_active(), 'batch': self.workspace._batch_snapshot()}

    def start_batch_run(self, options: BatchRunOptions) -> dict[str, Any]:
        if not MANUAL_GROUNDING_ENABLED:
            raise HTTPException(status_code=409, detail='Manual ontology grounding is paused.')
        unique_ids: list[str] = []
        seen_ids: set[str] = set()
        for pid in options.pdf_ids:
            if pid not in seen_ids:
                seen_ids.add(pid)
                unique_ids.append(pid)
        pdfs = [(pid, self.workspace._pdf_path(pid)) for pid in unique_ids]
        self._check_models_ready()
        run_opts = RunOptions(**{k: getattr(options, k) for k in RunOptions.model_fields})
        batch_id = uuid.uuid4().hex
        now = utc_now()
        items = [
            {
                'pdf_id': pid,
                'name': pdf.name,
                'title': pdf.stem,
                'status': 'queued',
                'attempts': 0,
                'max_attempts': 1 + options.max_retries,
                'job_id': None,
                'error': None,
            }
            for pid, pdf in pdfs
        ]
        with self.workspace._lock:
            if (getattr(self.workspace, '_grounding_tester_tokens', {})
                    or getattr(self.workspace, '_single_stage_tokens', {})
                    or self.workspace._batch_active()
                    or any(job['status'] in ACTIVE_STATUSES for job in self.workspace._jobs.values())):
                raise HTTPException(status_code=409, detail='A pipeline is already running. Wait for it to finish.')
            self.workspace._batch = {
                'id': batch_id,
                'status': 'running',
                'mode': options.mode,
                'started_at': now,
                'updated_at': now,
                'finished_at': None,
                'max_retries': options.max_retries,
                'current_index': 0,
                'current_pdf_id': pdfs[0][0],
                'current_job_id': None,
                'stop_requested': False,
                'items': items,
            }
        threading.Thread(
            target=self._batch_worker,
            args=(batch_id, run_opts, options.max_retries, options.mode),
            daemon=True,
            name=f'pdf-batch-{batch_id[:8]}',
        ).start()
        return self.workspace._batch_snapshot()

    def _batch_stop_requested(self, batch_id: str) -> bool:
        with self.workspace._lock:
            batch = self.workspace._batch
            return bool(not batch or batch.get('id') != batch_id or batch.get('stop_requested'))

    def _batch_worker(self, batch_id: str, base_options: RunOptions, max_retries: int, mode: str = 'full') -> None:
        stopped = False
        try:
            with self.workspace._lock:
                total = len((self.workspace._batch or {}).get('items', []))
            for idx in range(total):
                if self._batch_stop_requested(batch_id):
                    stopped = True
                    break
                with self.workspace._lock:
                    item = self.workspace._batch['items'][idx]
                    pid = item['pdf_id']
                pdf = self.workspace._pdf_path(pid)
                output = self.workspace._output_dir(pdf)
                if mode == 'ground_only':
                    try:
                        saved_grounding_claims(output)
                    except ValueError as exc:
                        with self.workspace._lock:
                            self.workspace._batch['items'][idx].update(
                                status='skipped',
                                error=str(exc),
                            )
                            self.workspace._batch['updated_at'] = utc_now()
                        continue
                max_attempts = 1 + max_retries
                for attempt in range(1, max_attempts + 1):
                    if self._batch_stop_requested(batch_id):
                        stopped = True
                        with self.workspace._lock:
                            self.workspace._batch['items'][idx]['status'] = 'stopped'
                        break
                    job_id = None
                    try:
                        ground_only = mode == 'ground_only'
                        use_resume = False
                        if not ground_only and attempt > 1:
                            summary = self.workspace._read_json(output / 'summary.json', {}) or {}
                            ext_cov = summary.get('extraction_coverage') if isinstance(summary, dict) else {}
                            domain_matches = (base_options.paper_domain == 'auto'
                                              or summary.get('paper_domain') == base_options.paper_domain)
                            if isinstance(ext_cov, dict) and ext_cov.get('complete') is True and domain_matches:
                                try:
                                    saved_grounding_claims(output)
                                    ground_only = True
                                except ValueError:
                                    ground_only = False
                            if not ground_only:
                                try:
                                    self.workspace.resume_metadata(
                                        output,
                                        pdf,
                                        replace(self.workspace.Settings(), thinking=base_options.thinking.model_dump()),
                                        base_options.max_pages,
                                        base_options.claims_per_packet,
                                        extraction_mode=base_options.extraction_mode,
                                        target_words=base_options.extraction_target_words,
                                    )
                                    use_resume = True
                                except (ValueError, OSError):
                                    use_resume = False
                        if ground_only:
                            worker_opts = GroundingOptions(thinking=base_options.thinking)
                            job_snap = self._start_grounding_job(pid, worker_opts, allow_batch=True, spawn_thread=False)
                        else:
                            worker_opts = base_options
                            job_snap = self.workspace._start_document_run(
                                pid,
                                base_options,
                                resume=use_resume,
                                full=True,
                                allow_batch=True,
                                spawn_thread=False,
                                skip_health_check=True,
                            )
                        job_id = job_snap['id']
                        with self.workspace._lock:
                            batch = self.workspace._batch
                            if batch and batch.get('id') == batch_id:
                                batch['current_index'] = idx
                                batch['current_pdf_id'] = pid
                                batch['current_job_id'] = job_id
                                batch['updated_at'] = utc_now()
                                batch['items'][idx].update(
                                    status='running',
                                    attempts=attempt,
                                    job_id=job_id,
                                    error=None,
                                )
                        self.workspace._worker(job_id, worker_opts)
                        with self.workspace._lock:
                            job_rec = self.workspace._jobs.get(job_id, {})
                            final_status = job_rec.get('status')
                            final_error = job_rec.get('error')
                    except Exception as exc:
                        final_status = 'failed'
                        final_error = getattr(exc, 'detail', None) or str(exc)

                    if final_status == 'completed':
                        with self.workspace._lock:
                            self.workspace._batch['items'][idx].update(status='completed', error=None)
                            self.workspace._batch['updated_at'] = utc_now()
                        break
                    if final_status == 'stopped' or self._batch_stop_requested(batch_id):
                        stopped = True
                        with self.workspace._lock:
                            self.workspace._batch['items'][idx]['status'] = 'stopped'
                            self.workspace._batch['updated_at'] = utc_now()
                        break

                    # Failed attempt: retry this PDF before moving on.
                    with self.workspace._lock:
                        self.workspace._batch['items'][idx]['error'] = final_error
                        self.workspace._batch['updated_at'] = utc_now()
                    if attempt < max_attempts:
                        with self.workspace._lock:
                            self.workspace._batch['items'][idx]['status'] = 'retrying'
                        if job_id and job_id in self.workspace._jobs:
                            self.workspace._emit(
                                job_id,
                                'warning',
                                f'Attempt {attempt}/{max_attempts} failed for {pdf.name}; restarting this PDF ({final_error}).',
                            )
                        delay = float(getattr(self.workspace, '_BATCH_RETRY_DELAY_SECONDS', 5.0) or 0.0)
                        deadline = time.monotonic() + max(0.0, delay)
                        while time.monotonic() < deadline:
                            if self._batch_stop_requested(batch_id):
                                stopped = True
                                break
                            time.sleep(min(0.25, max(0.0, deadline - time.monotonic())))
                        if stopped:
                            with self.workspace._lock:
                                self.workspace._batch['items'][idx]['status'] = 'stopped'
                            break
                    else:
                        with self.workspace._lock:
                            self.workspace._batch['items'][idx]['status'] = 'failed'
                            self.workspace._batch['updated_at'] = utc_now()
                if stopped:
                    break
        finally:
            now = utc_now()
            with self.workspace._lock:
                batch = self.workspace._batch
                if batch and batch.get('id') == batch_id:
                    was_stopped = stopped or bool(batch.get('stop_requested'))
                    if was_stopped:
                        for entry in batch.get('items', []):
                            if entry.get('status') in {'queued', 'retrying'}:
                                entry['status'] = 'stopped'
                    batch['current_pdf_id'] = None
                    batch['current_job_id'] = None
                    batch['status'] = 'stopped' if was_stopped else 'completed'
                    batch['finished_at'] = now
                    batch['updated_at'] = now

    def stop_batch(self) -> dict[str, Any]:
        with self.workspace._lock:
            batch = self.workspace._batch
            if not batch or batch.get('status') not in ACTIVE_STATUSES:
                return self.workspace._batch_snapshot() or {'status': 'idle', 'items': []}
            batch['stop_requested'] = True
            batch['status'] = 'stopping'
            batch['updated_at'] = utc_now()
            current_job_id = batch.get('current_job_id')
        if current_job_id:
            try:
                self.stop_job(current_job_id)
            except HTTPException:
                pass
        return self.workspace._batch_snapshot() or {'status': 'stopped', 'items': []}


def create_router(workspace):
    views = RunsRoutes(workspace)
    router = APIRouter()
    router.add_api_route('/api/pdfs/{pdf_id}/run', views.start_run, methods=['POST'], status_code=202)
    router.add_api_route('/api/pdfs/{pdf_id}/run-full', views.start_run_full, methods=['POST'], status_code=202)
    router.add_api_route('/api/runs/batch', views.start_batch_run, methods=['POST'], status_code=202)
    router.add_api_route('/api/runs/batch', views.batch_status, methods=['GET'])
    router.add_api_route('/api/runs/batch/stop', views.stop_batch, methods=['POST'], status_code=202)
    router.add_api_route('/api/pdfs/{pdf_id}/resume', views.resume_run, methods=['POST'], status_code=202)
    router.add_api_route('/api/pdfs/{pdf_id}/redo-external-validation', views.redo_external_validation, methods=['POST'], status_code=202)
    router.add_api_route('/api/pdfs/{pdf_id}/recovery', views.recovery_options, methods=['GET'])
    router.add_api_route('/api/pdfs/{pdf_id}/claims/{candidate_id}/source-review', views.review_source, methods=['POST'])
    router.add_api_route('/api/pdfs/{pdf_id}/claims/{candidate_id}/{action}', views.start_claim_action, methods=['POST'], status_code=202)
    router.add_api_route('/api/jobs/{job_id}/stop', views.stop_job, methods=['POST'], status_code=202)
    router.add_api_route('/api/jobs/{job_id}', views.job_status, methods=['GET'])
    router.add_api_route('/api/pdfs/{pdf_id}/assemble-pathways', views.start_pathway_assembly, methods=['POST'], status_code=202)
    router.add_api_route('/api/pdfs/{pdf_id}/ground-claims', views.start_grounding, methods=['POST'], status_code=202)
    return router, views
