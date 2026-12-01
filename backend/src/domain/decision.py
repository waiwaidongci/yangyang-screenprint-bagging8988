"""Handoff criterion for 丝印版退版耗液量."""


RULE = {"metric": 'holdout_strip_mae', "operator": '<=', "threshold": 24,
        "success_action": 'portion_screen_reclaim_bath', "fallback_action": 'check_screen_bath_capacity'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
