"""Late measuring-cup calibration findings and the handoff rules they trigger.

A measuring cup may have been misread for a period. The calibration finding
arrives late and is traced by ``cup_id`` plus the reading instant
(``observed_at``).  The traced observations split into two kinds of impact:

* a misread that entered training or the prepared-fluid buffer (a completed
  sample, ``observed == 1``) stops the handoff; the misread rows are removed,
  the calculation is rerun and the result is reviewed again;
* a misread that only reached the hold-for-review queue (a pending screen,
  ``observed == 0``) keeps the original forecast, but the remaining hold-for-
  review items are re-checked against the original threshold.  Fewer than
  ``MIN_REVIEW_ITEMS`` of them stops the handoff.
"""
from datetime import datetime

from src.domain.contract import MIN_REVIEW_ITEMS


def _coerce(value):
    if isinstance(value, datetime):
        return value
    if value is None:
        return None
    return datetime.fromisoformat(value)


def reading_in_window(row, cup_id, start, end):
    """True when an observation was taken with the cup during the error window."""
    if row.get("cup_id") != cup_id:
        return False
    instant = _coerce(row.get("observed_at"))
    if instant is None:
        return False
    start, end = _coerce(start), _coerce(end)
    return start <= instant <= end


def trace_rows(rows, cup_id, start, end):
    """All observations the misread cup touched during the usage window."""
    return [row for row in rows if reading_in_window(row, cup_id, start, end)]


def split_impact(traced):
    """Partition traced rows into training/buffer rows and hold-for-review rows."""
    training = [row for row in traced if row["observed"] == 1]
    hold_for_review = [row for row in traced if row["observed"] == 0]
    return training, hold_for_review


def impacted_dataset_ids(rows, cup_id, start, end):
    """Trace by cup and usage period: every traced row is a misread reading."""
    return {row["id"] for row in trace_rows(rows, cup_id, start, end)}


def exclude_rows(rows, excluded_ids):
    """Drop the misread readings so the run can be recomputed without them."""
    dropped = set(excluded_ids)
    return [row for row in rows if row["id"] not in dropped]


def assess_impact(rows, cup_id, start, end):
    """Classify a calibration finding against one observation batch.

    Returns a serialisable summary the service layer persists and the API
    exposes.  ``impact`` is ``training`` whenever a completed sample was
    misread (it fed the fit or the prepared-fluid buffer), otherwise
    ``hold_for_review`` when only pending screens were touched, else ``none``.
    """
    traced = trace_rows(rows, cup_id, start, end)
    training, hold_for_review = split_impact(traced)
    if training:
        impact = "training"
    elif hold_for_review:
        impact = "hold_for_review"
    else:
        impact = "none"
    return {
        "impact": impact,
        "traced_count": len(traced),
        "training_count": len(training),
        "hold_for_review_count": len(hold_for_review),
        "observation_ids": [row["id"] for row in traced],
        "training_ids": [row["id"] for row in training],
        "hold_for_review_ids": [row["id"] for row in hold_for_review],
    }


def filtered_records(report, quarantined_ids):
    """Artifact records left after misread hold-for-review items are removed.

    A training-impact run is stopped outright and never reaches this path.
    """
    dropped = set(quarantined_ids)
    return [row for row in report["artifact"]["records"] if row["id"] not in dropped]


def review_gate(report, surviving_records):
    """Re-check the surviving hold-for-review items against the original rule."""
    original = report["artifact"]["records"]
    original_review = [row for row in original if row["review"]]
    surviving_review = [row for row in surviving_records if row["review"]]
    return {
        "review_original": len(original_review),
        "review_remaining": len(surviving_review),
        "review_removed": len(original_review) - len(surviving_review),
        "min_review_items": MIN_REVIEW_ITEMS,
        "review_gate_met": len(surviving_review) >= MIN_REVIEW_ITEMS,
    }


def handoff_status(report, impact, quarantined_ids):
    """Decide whether an approved run's handoff may still be released/claimed.

    ``impact`` is the combined impact of every calibration finding that touches
    the run's dataset (``none``, ``hold_for_review`` or ``training``).
    """
    if impact == "training":
        return {
            "status": "stopped",
            "reason": "misread_entered_training",
            "detail": "A misread reading entered training or prepared-fluid "
                      "calculation. Recompute without it and review again.",
            "review_gate": None,
        }
    if impact == "hold_for_review":
        records = filtered_records(report, quarantined_ids)
        gate = review_gate(report, records)
        if not gate["review_gate_met"]:
            return {
                "status": "stopped",
                "reason": "insufficient_hold_for_review",
                "detail": "Fewer than the required hold-for-review items remain "
                          "after removing misread readings.",
                "review_gate": gate,
            }
        return {
            "status": "released_with_quarantine",
            "reason": "hold_for_review_quarantined",
            "detail": "Misread readings only reached hold-for-review; the "
                      "original forecast is retained and the surviving items "
                      "pass the original threshold.",
            "review_gate": gate,
        }
    return {
        "status": "released",
        "reason": "unaffected",
        "detail": "No misread reading was used by this handoff.",
        "review_gate": None,
    }
