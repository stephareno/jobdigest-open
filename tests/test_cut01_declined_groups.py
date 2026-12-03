"""CUT-01: Declined notes that repeat the same reason for the same kind of role
count as one note in the scoring prompt; the USAJOBS pay plan on each posting."""

import scorer
from sources import usajobs

FEDERAL = ["Supervisory IT Specialist (INFOSEC)", "SUPERVISORY IT SPECIALIST (PLCYPLN)",
           "Supervisory IT Specialist.", "Supervisory IT Specialist (Security)",
           "Supervisory Information Technology Specialist (Head, Service Desk Operations)",
           "SUPERVISORY INFORMATION TECHNOLOGY SPECIALIST(PLCYPLN)",
           "Supervisory IT Specialist (Project Manager), GS-2210-15 FPL GS-15 (DH)",
           "Supervisory IT Specialist", "Supervisory IT Specialist (Director of Operations)",
           "Supervisory IT Specialist (INFOSEC) (Chief, Capability and Service Requirements)",
           "Supervisory IT Specialist (Customer Support)", "Supervisory IT Specialist (APPSW)",
           "Supervisory IT Specialist (NETWORK)", "Supervisory IT Specialist (SYSADMIN)",
           "Supervisory IT Specialist (DATAMGT)", "Supervisory IT Specialist (OS)",
           "Supervisory IT Specialist (ENTARCH)"]


def _notes(lines):
    return [l for l in lines.splitlines()[1:] if l.startswith("  - ")]


def test_seventeen_near_identical_notes_take_one_slot():
    assert len(FEDERAL) == 17
    feedback = [{"company": f"Agency {i}", "title": t, "notes": "Too junior" + ("." if i % 2 else "")}
                for i, t in enumerate(FEDERAL)]
    lines = _notes(scorer._format_feedback(feedback))
    assert len(lines) == 1
    assert lines[0].startswith("  - 17 roles like Supervisory IT Specialist (Agency 0, Agency 1, Agency 2, ...)")
    assert lines[0].endswith(": Too junior")


def test_unrelated_notes_keep_their_slots_after_a_pattern():
    feedback = [{"company": f"Agency {i}", "title": t, "notes": "Too junior"} for i, t in enumerate(FEDERAL)]
    feedback += [{"company": f"Co {i}", "title": f"VP of IT {i}", "notes": f"reason {i}"} for i in range(19)]
    lines = _notes(scorer._format_feedback(feedback))
    assert len(lines) == scorer.FEEDBACK_NOTES_MAX == 20
    assert "Co 18 / VP of IT 18: reason 18" in lines[-1]


def test_a_different_reason_or_kind_is_its_own_note():
    feedback = [{"company": "A", "title": "Supervisory IT Specialist (INFOSEC)", "notes": "Too junior"},
                {"company": "B", "title": "Supervisory IT Specialist (OS)", "notes": "Wrong city"},
                {"company": "C", "title": "Supervisory IT Program Manager", "notes": "Too junior"},
                {"company": "D", "title": "Supervisory IT Specialist", "notes": "too junior!"}]
    groups = scorer.group_feedback(feedback)
    assert [(g["count"], g["companies"]) for g in groups] == [(2, ["A", "D"]), (1, ["B"]), (1, ["C"])]
    lines = _notes(scorer._format_feedback(feedback))
    assert lines[1] == "  - B / Supervisory IT Specialist (OS): Wrong city"


def test_role_kind():
    assert scorer.role_kind("SUPERVISORY INFORMATION TECHNOLOGY SPECIALIST(PLCYPLN)") == "supervisory it specialist"
    assert scorer.role_kind("Supervisory IT Specialist (Project Manager), GS-2210-15") == "supervisory it specialist"
    assert scorer.role_kind("Director - IT Operations") == "director"
    assert scorer.role_kind("Vice President of Information Technology") == "vice president of it"


def test_feedback_input_is_not_changed():
    feedback = [{"company": "A", "title": "X", "notes": "n"}, {"company": "B", "title": "X", "notes": "n"}]
    before = [dict(f) for f in feedback]
    scorer._format_feedback(feedback)
    assert feedback == before


def test_usajobs_job_carries_its_pay_plan():
    item = {"MatchedObjectId": "1", "MatchedObjectDescriptor": {"PositionTitle": "Deputy CIO",
                                                                "JobGrade": [{"Code": "ES"}]}}
    assert usajobs.to_job(item)["pay_plan"] == "ES"
    item["MatchedObjectDescriptor"]["JobGrade"] = []
    assert usajobs.to_job(item)["pay_plan"] == ""
