"""Golden set: every real production mistake stays caught. Runs offline, in the normal test suite.

To add a case after an incident: put the bad output, exactly as it went out, in cases.json
(gate_cases for content mistakes, code_regressions for a test that pins a code fix).
"""

import json
from pathlib import Path

import pytest

from src import quality_gate

CASES = json.loads((Path(__file__).parent / "cases.json").read_text())
CHECKS = {
    "attribution": lambda rec, src: quality_gate.check_attribution(rec),
    "source_tier": lambda rec, src: quality_gate.check_source_tier(rec.get("source_url", "")),
    "numeric_grounding": lambda rec, src: quality_gate.check_numeric_grounding(rec, src),
    "banned_content": lambda rec, src: quality_gate.check_banned_content(rec),
    "caption_limits": lambda rec, src: quality_gate.check_caption_limits(rec),
}


@pytest.mark.parametrize("case", CASES["gate_cases"], ids=[c["id"] for c in CASES["gate_cases"]])
def test_gate_case(case):
    rec = dict(case["record"])
    if isinstance(rec.get("captions_json"), dict):
        rec["captions_json"] = json.dumps(rec["captions_json"])
    res = CHECKS[case["check"]](rec, case.get("source_text", ""))
    assert res["name"] == case["check"]
    assert res["passed"] is case["expect_pass"], f"{case['id']}: {res['detail']}"


@pytest.mark.parametrize("reg", CASES["code_regressions"], ids=[r["id"] for r in CASES["code_regressions"]])
def test_code_regression_test_still_exists(reg):
    """The test that pins each code fix must not be deleted or renamed."""
    path, name = reg["test"].split("::")
    src = (Path(__file__).resolve().parents[2] / path).read_text()
    assert f"def {name}(" in src, f"{reg['id']}: regression test {reg['test']} is gone"
