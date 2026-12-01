import csv
import io

from src.database import pool
from src.domain import calibration as quarantine_domain
from src.domain.contract import PRIMARY_OUTPUT, RESOURCE
from src.enums import Verdict
from src.errors import Problem
from src.models import calibration as quarantine_model, reviews, runs


def _quarantine(conn, dataset_id):
    return quarantine_model.quarantine_for_dataset(conn, dataset_id)


def _impact(quarantined):
    kinds = set(quarantined.values())
    if 1 in kinds:
        return "training"
    if 0 in kinds:
        return "hold_for_review"
    return "none"


def publication(run_id):
    with pool.connection() as conn:
        run = runs.retrieve(conn, run_id)
        if run is None:
            raise Problem(404, "run_missing", "Run was not found.")
        review = reviews.retrieve(conn, run_id)
        quarantined = _quarantine(conn, run["dataset_id"])
    if review is None or review["verdict"] != Verdict.APPROVE:
        raise Problem(409, "release_not_approved", "Publication requires reviewer approval.")
    impact = _impact(quarantined)
    handoff = quarantine_domain.handoff_status(run["report"], impact, set(quarantined))
    return {
        "release_id": run_id,
        "resource": RESOURCE,
        "dataset_id": run["dataset_id"],
        "dataset_sha256": run["report"]["dataset_sha256"],
        "handoff": run["report"]["handoff"],
        "handoff_status": handoff,
        "quarantined_ids": sorted(quarantined),
        "diagnostics": run["report"]["diagnostics"],
        "artifact": run["report"]["artifact"],
        "review": review,
    }


def render_csv(release):
    artifact = release["artifact"]
    # Mirror the releasable view: drop rows quarantined as misread readings.
    records = artifact["records"]
    quarantined = set(release.get("quarantined_ids", ()))
    if quarantined:
        records = quarantine_domain.filtered_records(release, quarantined)
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=artifact["columns"])
    writer.writeheader()
    for row in records:
        # Untrusted sample IDs and categories must not become spreadsheet formulas.
        safe = {
            key: "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
            for key, value in row.items()
        }
        writer.writerow(safe)
    return buffer.getvalue()


def artifact_slice(run_id, mode, limit, offset):
    """Read a release's lineage and matching rows in their published order.

    A stopped handoff cannot be handed out. When only hold-for-review items
    were misread, the original forecast is retained but the quarantined rows
    are removed before the surviving items are re-checked and paged.
    """
    release = publication(run_id)
    if release["handoff_status"]["status"] == "stopped":
        raise Problem(409, "handoff_stopped", release["handoff_status"]["detail"])
    artifact = release["artifact"]
    rows = artifact["records"]
    quarantined = set(release["quarantined_ids"])
    if quarantined:
        rows = quarantine_domain.filtered_records(release, quarantined)
    if mode == "review":
        rows = [row for row in rows if row["review"]]
    elif mode == "routine":
        rows = [row for row in rows if not row["review"]]
    return release, artifact["columns"], rows, rows[offset:offset + limit]


def view_metadata(release, total, offset):
    return {"run_id": release["release_id"], "dataset_sha256": release["dataset_sha256"],
            "action": release["handoff"]["action"], "total": total, "offset": offset}

def workflow_view(run_id, mode, limit, offset, selecting):
    """Expose an approved prediction as a bounded worklist for the receiving shift."""
    release, _, rows, page = artifact_slice(run_id, mode, limit, offset)
    if selecting and selecting != PRIMARY_OUTPUT:
        raise Problem(422, "invalid_work_plan_field", "Use this workflow's primary result for work planning.")
    # Totals describe the rows that are actually releasable after quarantine,
    # so they stay consistent with the paged items.
    inspect = sum(bool(row["review"]) for row in rows)
    return {**view_metadata(release, len(rows), offset), "estimate_field": PRIMARY_OUTPUT,
            "inspect_total": inspect, "routine_total": len(rows) - inspect,
            "items": [work_item(row) for row in page]}

def work_item(row):
    return {"id": row["id"], "estimate": row[PRIMARY_OUTPUT],
            "disposition": "inspect" if row["review"] else "routine"}


GROUP_FIELD = 'bath_action'
QUANTITY_FIELD = 'predicted_strip_ml'


def group_key(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def grouped_view(run_id, mode, limit, offset, selecting, group):
    """Group eligible records before an optional per-group page is selected."""
    release, _, candidates, _ = artifact_slice(run_id, mode, limit, offset)
    groups = {}
    for row in candidates:
        key = group_key(row[GROUP_FIELD])
        aggregate = groups.setdefault(key, {"count": 0, "review_count": 0})
        aggregate["count"] += 1
        aggregate["review_count"] += int(row["review"])
        if QUANTITY_FIELD:
            aggregate["quantity"] = aggregate.get("quantity", 0) + row[QUANTITY_FIELD]
    if QUANTITY_FIELD:
        for aggregate in groups.values():
            aggregate["quantity"] = round(aggregate["quantity"], 6)
    if group is not None and group not in groups:
        raise Problem(404, "handoff_group_missing", "No released records match that group and mode.")
    if group is None:
        view = workflow_view(run_id, mode, limit, offset, selecting)
    else:
        rows = [row for row in candidates if group_key(row[GROUP_FIELD]) == group]
        # Select after filtering by group so large groups still paginate correctly.
        template = workflow_view(run_id, mode, 1, 0, selecting)
        columns = template.get("columns")
        page = rows[offset:offset + limit]
        if columns:
            items = [{column: row[column] for column in columns} for row in page]
        elif "estimate_field" in template:
            items = [work_item(row) for row in page]
        else:
            items = page
        view = {**template, **view_metadata(release, len(rows), offset), "items": items}
    view.update(group_by=GROUP_FIELD, group_totals=groups, quantity_field=QUANTITY_FIELD,
                selected_group=group)
    return view
