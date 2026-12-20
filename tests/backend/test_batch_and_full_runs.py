"""Tests for one-click run-full and overnight multi-PDF batch runs with per-PDF retry."""
from __future__ import annotations

import importlib
import time
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend.config.settings import Settings
from backend.shared.cancellation import check_cancelled
from backend.shared.jobs import ACTIVE_STATUSES


@pytest.fixture
def batch_api(tmp_path, monkeypatch):
    module = importlib.import_module('backend.api.app')
    pdfs = {}
    for name in ('doc_a', 'doc_b', 'doc_c'):
        p = tmp_path / f'{name}.pdf'
        p.write_bytes(b'fixture')
        pdfs[name] = p
    monkeypatch.setattr(module, '_jobs', {})
    monkeypatch.setattr(module, '_cancellations', {})
    monkeypatch.setattr(module, '_batch', None)
    monkeypatch.setattr(module, '_BATCH_RETRY_DELAY_SECONDS', 0.01)
    monkeypatch.setattr(module, '_pdf_map', lambda: pdfs)
    monkeypatch.setattr(module, '_output_dir', lambda p: tmp_path / 'output' / p.stem)
    monkeypatch.setattr(module, 'ONTOLOGY_DIR', tmp_path / 'output')
    monkeypatch.setattr(module, 'refresh_saved_views', lambda *a: None)
    monkeypatch.setattr(
        module,
        'OpenCodeClient',
        lambda *_: SimpleNamespace(health_check=lambda: {'models': list(Settings().task_models.values())}),
    )
    return module, TestClient(module.app), pdfs


def _wait_for_job(client, job_id, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get(f'/api/jobs/{job_id}')
        data = res.json()
        if data['status'] not in ACTIVE_STATUSES:
            return data
        time.sleep(0.02)
    raise AssertionError(f'Timed out waiting for job {job_id}')


def _wait_for_batch(client, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        res = client.get('/api/runs/batch').json()
        batch = res.get('batch')
        if batch and batch['status'] not in ACTIVE_STATUSES:
            return batch
        time.sleep(0.02)
    raise AssertionError('Timed out waiting for batch')


def test_run_full_executes_extraction_and_grounding_in_one_job(batch_api, monkeypatch):
    module, client, _ = batch_api
    calls = []

    def fake_extract(pdf, *args, **kwargs):
        calls.append(('extract', pdf.stem, kwargs.get('resume')))
        return {'run_status': 'completed', 'extracted': 3, 'ready_to_inspect': 3}

    def fake_ground(_ont_dir, out_dir, *args, **kwargs):
        calls.append(('ground', out_dir.name))
        return {'run_status': 'completed', 'grounded_claims': 3}

    monkeypatch.setattr(module, 'run_pipeline', fake_extract)
    monkeypatch.setattr(module, 'assemble_saved_pathways', fake_ground)

    started = client.post('/api/pdfs/doc_a/run-full', json={})
    assert started.status_code == 202
    job = _wait_for_job(client, started.json()['id'])
    assert job['status'] == 'completed'
    assert calls == [('extract', 'doc_a', False), ('ground', 'doc_a')]


def test_batch_auto_retries_failed_pdf_and_continues_through_queue(batch_api, monkeypatch):
    module, client, _ = batch_api
    attempts_by_doc = {'doc_a': 0, 'doc_b': 0, 'doc_c': 0}

    def fake_extract(pdf, *args, **kwargs):
        stem = pdf.stem
        attempts_by_doc[stem] += 1
        if stem == 'doc_b' and attempts_by_doc[stem] == 1:
            raise RuntimeError('Transient provider timeout on doc_b')
        if stem == 'doc_c':
            raise RuntimeError('Persistent failure on doc_c')
        return {'run_status': 'completed', 'extracted': 2, 'ready_to_inspect': 2}

    def fake_ground(_ont_dir, out_dir, *args, **kwargs):
        return {'run_status': 'completed', 'grounded_claims': 2}

    monkeypatch.setattr(module, 'run_pipeline', fake_extract)
    monkeypatch.setattr(module, 'assemble_saved_pathways', fake_ground)

    res = client.post('/api/runs/batch', json={'pdf_ids': ['doc_a', 'doc_b', 'doc_c'], 'max_retries': 2})
    assert res.status_code == 202
    batch = _wait_for_batch(client)
    assert batch['status'] == 'completed'
    by_id = {item['pdf_id']: item for item in batch['items']}
    assert by_id['doc_a']['status'] == 'completed'
    assert by_id['doc_a']['attempts'] == 1
    assert by_id['doc_b']['status'] == 'completed'
    assert by_id['doc_b']['attempts'] == 2
    assert by_id['doc_c']['status'] == 'failed'
    assert by_id['doc_c']['attempts'] == 3
    assert 'Persistent failure on doc_c' in by_id['doc_c']['error']


def test_stop_batch_cancels_active_pdf_and_stops_remaining_queue(batch_api, monkeypatch):
    module, client, _ = batch_api
    entered = Event()
    release = Event()

    def slow_extract(pdf, *args, **kwargs):
        entered.set()
        for _ in range(200):
            check_cancelled()
            if release.wait(0.02):
                break
        return {'run_status': 'completed', 'extracted': 1}

    monkeypatch.setattr(module, 'run_pipeline', slow_extract)
    monkeypatch.setattr(module, 'assemble_saved_pathways', lambda *a, **kw: {'run_status': 'completed'})

    res = client.post('/api/runs/batch', json={'pdf_ids': ['doc_a', 'doc_b'], 'max_retries': 1})
    assert res.status_code == 202
    assert entered.wait(2.0)

    stop_res = client.post('/api/runs/batch/stop')
    assert stop_res.status_code == 202
    batch = _wait_for_batch(client)
    release.set()
    assert batch['status'] == 'stopped'
    by_id = {item['pdf_id']: item for item in batch['items']}
    assert by_id['doc_a']['status'] == 'stopped'
    assert by_id['doc_b']['status'] == 'stopped'


def test_batch_ground_only_retries_failed_pdf_skips_unextracted_and_continues(batch_api, monkeypatch):
    module, client, _ = batch_api
    routes_module = importlib.import_module('backend.api.routes.runs')
    extract_calls = []
    ground_attempts = {'doc_a': 0, 'doc_b': 0, 'doc_c': 0}

    def fake_extract(*args, **kwargs):
        extract_calls.append(args)
        raise AssertionError('run_pipeline must never be called in ground_only batch mode')

    def fake_saved_claims(output):
        if output.name == 'doc_b':
            raise ValueError('No saved claims for doc_b')
        return [{'candidate_id': 'c1'}]

    def fake_ground(_ont_dir, out_dir, *args, **kwargs):
        stem = out_dir.name
        ground_attempts[stem] += 1
        if stem == 'doc_c' and ground_attempts[stem] == 1:
            raise RuntimeError('Transient grounding timeout on doc_c')
        return {'run_status': 'completed', 'grounded_claims': 1}

    monkeypatch.setattr(module, 'run_pipeline', fake_extract)
    monkeypatch.setattr(module, 'assemble_saved_pathways', fake_ground)
    monkeypatch.setattr(routes_module, 'saved_grounding_claims', fake_saved_claims)

    res = client.post(
        '/api/runs/batch',
        json={'pdf_ids': ['doc_a', 'doc_b', 'doc_c'], 'max_retries': 2, 'mode': 'ground_only'},
    )
    assert res.status_code == 202
    assert res.json()['mode'] == 'ground_only'
    batch = _wait_for_batch(client)
    assert batch['status'] == 'completed'
    assert extract_calls == []
    by_id = {item['pdf_id']: item for item in batch['items']}
    assert by_id['doc_a']['status'] == 'completed'
    assert by_id['doc_a']['attempts'] == 1
    assert by_id['doc_b']['status'] == 'skipped'
    assert by_id['doc_b']['attempts'] == 0
    assert by_id['doc_c']['status'] == 'completed'
    assert by_id['doc_c']['attempts'] == 2
