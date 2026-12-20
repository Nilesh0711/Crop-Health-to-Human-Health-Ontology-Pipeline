"""Integration and fallback tests for IBM Docling PDF parsing."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from pypdf import PdfReader
import pytest

from backend.stages.pdf_parsing.layout import LEGACY_PARSING_POLICY, PARSING_POLICY, PYPDF_PARSING_POLICY
from backend.stages.pdf_parsing.packets import iter_pdf_context_packets
from backend.stages.pdf_parsing.structure import inspect_pdf


def test_inspect_pdf_falls_back_cleanly_without_pdf_path_or_legacy_policy():
    page = SimpleNamespace(
        mediabox=SimpleNamespace(width=600, height=800),
        extract_text=lambda visitor_text=None: 'Potato tubers contain dietary potassium and vitamin C.',
    )
    reader = SimpleNamespace(pages=[page], outline=[])
    ins_no_path = inspect_pdf(reader)
    assert ins_no_path['parsing_policy'] == PARSING_POLICY
    assert ins_no_path['pages'][0]['layout']['method'] == 'plain'

    ins_legacy = inspect_pdf(reader, parsing_policy=LEGACY_PARSING_POLICY)
    assert ins_legacy['parsing_policy'] == LEGACY_PARSING_POLICY
    assert ins_legacy['pages'][0]['layout']['method'] == 'plain'

    ins_pypdf = inspect_pdf(reader, parsing_policy=PYPDF_PARSING_POLICY)
    assert ins_pypdf['parsing_policy'] == PYPDF_PARSING_POLICY


def test_docling_parses_glued_word_indian_potato_pdfs_cleanly(monkeypatch):
    vk_pdf = Path('pdf/VinodKumar_2024_Indian_SubHimalayan_Potato_Anthocyanin_Nutrition.pdf')
    bansal_pdf = Path('pdf/Bansal_2025_Indian_Potato_PSB_Biofertilizer_Soil_Nutrients.pdf')
    if not vk_pdf.is_file() or not bansal_pdf.is_file():
        pytest.skip('Curated Indian potato PDFs not present in workspace')
    model_cache = Path.home() / '.cache' / 'huggingface' / 'hub' / 'models--docling-project--docling-layout-heron'
    if not model_cache.is_dir():
        pytest.skip('Docling models are not cached locally for offline pytest')
    monkeypatch.setenv('HF_HUB_OFFLINE', '1')

    vk_ins = inspect_pdf(PdfReader(str(vk_pdf)), max_pages=9, pdf_path=vk_pdf)
    assert vk_ins['parsing_policy'] == 'docling-v1'
    assert vk_ins['pages'][8]['layout']['method'] == 'docling'
    vk_packets = list(iter_pdf_context_packets(vk_pdf, max_pages=9, inspection=vk_ins))
    vk_body = ' '.join(s['text'] for p in vk_packets for s in p['sentences'])
    assert 'purple potatoes have more phenolic content' in vk_body
    assert 'on the human body' in vk_body
    assert 'purplepotatoeshave' not in vk_body

    bansal_ins = inspect_pdf(PdfReader(str(bansal_pdf)), pdf_path=bansal_pdf)
    assert bansal_ins['parsing_policy'] == 'docling-v1'
    assert all(p['layout']['method'] == 'docling' for p in bansal_ins['pages'])
    bansal_packets = list(iter_pdf_context_packets(bansal_pdf, inspection=bansal_ins))
    bansal_body = ' '.join(s['text'] for p in bansal_packets for s in p['sentences'])
    assert 'aluminuminacidicsoils' not in bansal_body
    assert 'significantly improved' in bansal_body
