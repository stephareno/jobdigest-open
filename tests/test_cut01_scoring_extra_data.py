"""CUT-01: a scoring reply whose valid JSON object is followed by more text
("Extra data") is read, not recorded as a scoring error."""

import json
from types import SimpleNamespace

import pytest

import llm
import scorer

REPLY = {"score": 7, "rationale": {"company": "Agency.", "role": "Top IT seat.", "culture": "Culture: trust."},
         "function_fit": "leads_department", "criteria_hits": [], "work_model": "Remote"}
TRAILING = [
    "\n\nNote: I scored this on the description alone {no comp stated}.",
    '\n{"score": 3}',
    "\n```\nExplanation: the role {owns} the IT budget.",
]


@pytest.mark.parametrize("tail", TRAILING)
def test_parse_reads_the_first_object(tail):
    text = json.dumps(REPLY) + tail
    with pytest.raises(json.JSONDecodeError, match="Extra data"):
        json.loads(text[:text.rfind("}") + 1])       # the old read
    assert llm.parse_json(text) == REPLY


def test_other_bad_json_still_raises():
    with pytest.raises(ValueError):
        llm.parse_json('{"score": 7, "rationale": }')


@pytest.mark.parametrize("tail", TRAILING)
def test_a_reply_with_trailing_text_is_scored(monkeypatch, tail):
    usage = SimpleNamespace(input_tokens=1, output_tokens=1, cache_creation_input_tokens=0,
                            cache_read_input_tokens=0)
    calls = []
    monkeypatch.setattr(llm, "complete", lambda *a, **k: calls.append(1) or (json.dumps(REPLY) + tail, usage))
    result = scorer._score_single({"title": "Director of IT", "company": "Agency", "description": "Owns IT."})
    assert result["score"] == 7
    assert result["rationale"] != scorer.SCORING_ERROR
    assert len(calls) == 1                           # read the first time, no retry
