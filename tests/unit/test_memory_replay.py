import json

import pytest

from sqlmate.evaluation.memory_replay import verify_replay, write_replay


@pytest.mark.parametrize("enabled", [True, False])
def test_shared_replay_records_decisions_and_final_candidates(tmp_path, enabled):
    run = tmp_path / "replay"
    write_replay(run, enabled=enabled)
    items = (run / "items.jsonl").read_text().splitlines()
    assert verify_replay(run) == 10
    records = [json.loads(line) for line in items]
    assert records[0] == {
        "index": 1,
        "memory": {
            "category": "time_range",
            "status": "adopted" if enabled else "skipped",
            "reason": "default_applied" if enabled else "disabled",
            "hit": True if enabled else None,
        },
        "clarification_turns": 0 if enabled else 1,
        "terminal": "candidate_selected",
        "final_candidate_ref": 2 if enabled else 1,
    }
    assert records[1]["memory"]["status"] == ("overridden" if enabled else "skipped")
    assert records[1]["final_candidate_ref"] == 1
    assert records[2]["memory"]["status"] == ("miss" if enabled else "skipped")
    assert records[3]["memory"]["reason"] == ("read_error" if enabled else "disabled")
    assert records[7]["memory"]["status"] == ("ranked" if enabled else "skipped")
    assert records[-1]["terminal"] == "pending_clarification"
    assert records[-1]["final_candidate_ref"] is None


@pytest.mark.parametrize("tamper", [
    {"owner_id": "synthetic-a"},
    {"preference_value": "rolling_30d"},
    {"question": "本人订单"},
    {"memory": {"category": "time_range", "status": "adopted", "reason": "private message", "hit": True}},
    {"clarification_turns": True},
    {"final_candidate_ref": 99},
])
def test_verify_rejects_private_fields_and_invalid_decisions(tmp_path, tamper):
    run = tmp_path / "replay"
    write_replay(run, enabled=True)
    path = run / "items.jsonl"
    lines = path.read_text().splitlines()
    lines[0] = json.dumps({**json.loads(lines[0]), **tamper})
    path.write_text("\n".join(lines))
    with pytest.raises(ValueError, match="逐题字段"):
        verify_replay(run)
