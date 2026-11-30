from datetime import datetime, timezone

from src.repair_engine import rank_learned_rules

NOW = datetime(2026, 11, 29, tzinfo=timezone.utc)


def test_rank_dedupes_expires_and_prefers_recent_confident(monkeypatch):
    monkeypatch.setenv("LEARNED_RULES_MAX", "3")
    rules = [
        {"rule_id": "LR-001", "directive": "Old rule", "confidence": 0.99, "created_at": "2026-06-01T00:00:00Z"},
        {"rule_id": "LR-002", "directive": "Hook in 1.5s", "confidence": 0.90, "created_at": "2026-11-20T00:00:00Z"},
        {"rule_id": "LR-003", "directive": "hook in 1.5s", "confidence": 0.95, "created_at": "2026-11-20T00:00:00Z"},
        {"rule_id": "LR-004", "directive": "Show the product", "confidence": 0.80, "created_at": "2026-11-28T00:00:00Z"},
        {"rule_id": "LR-005", "directive": "Mid rule", "confidence": 0.90, "created_at": "2026-10-10T00:00:00Z"},
        {"rule_id": "LR-006", "directive": "Low rule", "confidence": 0.30, "created_at": "2026-11-28T00:00:00Z"},
    ]
    out = rank_learned_rules(rules, now=NOW)
    ids = [r["rule_id"] for r in out]
    assert "LR-001" not in ids               # expired (> 90 days)
    assert "LR-003" in ids                   # dedup kept the higher-confidence copy
    assert "LR-002" not in ids
    assert len(ids) == 3 and "LR-004" in ids  # newer rules (beyond the old [:4]) now reach the prompt
