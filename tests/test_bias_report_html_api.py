"""HTML bias reports keep the A4 rules and add a phone layout."""
import json
from pathlib import Path

from app.services.report_pdf import build_model_bias_html, build_report_html

FX = Path(__file__).parent / "fixtures"


def _load(name: str) -> dict:
    return json.loads((FX / name).read_text(encoding="utf-8"))


def _assert_phone_html(body: str):
    assert 'name="viewport"' in body
    assert "@page { size: A4;" in body
    phone_at = body.index("@media screen and (max-width: 720px)")
    wide_tiles = body.index(".tiles { display: grid; grid-template-columns: 1fr 1fr 1fr 1fr 1fr;")
    assert wide_tiles < phone_at
    phone = body[phone_at:]
    assert ".tiles, .timeline { grid-template-columns: 1fr 1fr; }" in phone
    assert ".two-col, .gauges, .kv, .ph-grid { grid-template-columns: 1fr; }" in phone
    assert "min-width: 150mm" in phone


def test_dataset_html_stacks_only_on_a_phone():
    html = build_report_html(_load("bias_report_v2.json"), _load("transformation_report_v3.json"))
    _assert_phone_html(html)
    assert "AutoDW report" in html


def test_model_bias_html_stacks_only_on_a_phone():
    html = build_model_bias_html(_load("model_bias_report_v1.json"), _load("bias_report_v2.json"))
    _assert_phone_html(html)
    assert "AutoDW model bias report" in html
