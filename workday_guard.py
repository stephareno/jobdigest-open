# workday_guard.py — stop asking Workday when it refuses this machine (CUT-01)
#
# Workday can refuse a whole address range: since 2026-11-16 it answers
# GitHub-hosted runners with HTTP 429 on the first request of every run.
# Asking the remaining ~300 boards then only burns the run's time on retries.
#
# The rule, once per run (main.fetch_run calls reset()): the first search
# request to each of the first PROBE_TENANTS different Workday tenants decides
# it. If all of them still return 429 after their retries, the guard trips and
# every remaining Workday board in the run is skipped: no request, no retry,
# reported as skipped, not failed. If any of them gets any other answer (a
# success, or a different error such as one tenant's 404), the rule is settled
# for the run and never trips. The next run starts undecided again.
#
# Thread-safe: the startup tier asks Workday from several workers at once.

import threading

PROBE_TENANTS = 3

_lock = threading.Lock()
_decided = []        # tenants whose first request decided, in order: (tenant, refused)
_settled = False
_tripped = False
_skipped = 0


class WorkdaySkipped(Exception):
    """Raised instead of a Workday request once the guard has tripped."""


def reset():
    global _settled, _tripped, _skipped
    with _lock:
        _decided.clear()
        _settled = _tripped = False
        _skipped = 0


def record(tenant, refused):
    """The outcome of a tenant's first search request, after its retries:
    refused=True for a final 429, False for anything else."""
    global _settled, _tripped
    with _lock:
        if _settled or any(t == tenant for t, _ in _decided):
            return
        _decided.append((tenant, refused))
        if len(_decided) == PROBE_TENANTS or not refused:
            _settled = True
            _tripped = len(_decided) == PROBE_TENANTS and all(r for _, r in _decided)


def tripped():
    return _tripped


def asked():
    """True once any Workday tenant's first request has been recorded this run."""
    return bool(_decided)


def note_skipped():
    global _skipped
    with _lock:
        _skipped += 1


def skipped():
    return _skipped


def summary_line():
    """The run's one log line about it, or "" when the guard did not trip."""
    return f"Workday is refusing this runner; skipped {_skipped} boards" if _tripped else ""
