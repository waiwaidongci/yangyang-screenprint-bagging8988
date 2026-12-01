"""Portion screen reclaim solution using bootstrap-aggregated additive splines."""

import numpy as np
from sklearn.ensemble import BaggingRegressor
from sklearn.linear_model import Ridge
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import SplineTransformer

from src.domain.numeric import matrix, number


FEATURES = ("mesh_area_cm2", "residue_pct", "dry_minutes")
BATH_SINGLE_PORTION_ML = 235


def fit_model(features, consumption, indices, members):
    member = make_pipeline(
        SplineTransformer(n_knots=5, degree=2, include_bias=False, extrapolation="linear"),
        Ridge(alpha=0.18)
    )
    ensemble = BaggingRegressor(
        estimator=member, n_estimators=members, max_samples=0.86, bootstrap=True, random_state=712
    )
    return ensemble.fit(features[indices], consumption[indices])


def evaluate(rows, params):
    rows = sorted(rows, key=lambda row: row["id"])
    characteristics = matrix(rows, FEATURES)
    volumes = matrix(rows, ["strip_ml"]).ravel()
    historical = np.array([i for i, row in enumerate(rows) if row["observed"]], dtype=int)
    pending = np.array([i for i, row in enumerate(rows) if not row["observed"]], dtype=int)
    if len(historical) < 32 or np.ptp(volumes[historical]) < 4:
        raise ValueError("At least 32 completed mesh samples with varied solution use are required.")
    if np.any(np.ptp(characteristics[historical], axis=0) <= 1e-6):
        raise ValueError("Every process input must vary in the training mesh samples.")

    training, validation = train_test_split(historical, test_size=0.25, random_state=31)
    fit, calibration = train_test_split(training, test_size=0.23, random_state=62)
    model = fit_model(characteristics, volumes, fit, params.members)
    calibration_error = volumes[calibration] - model.predict(characteristics[calibration])
    buffer_ml = max(0.0, float(np.quantile(calibration_error, 0.9)))
    held = np.maximum(0, model.predict(characteristics[validation]))

    indices = pending if pending.size else validation
    release_inputs = characteristics[indices]
    base_predictions = np.array([member.predict(release_inputs) for member in model.estimators_])
    estimated = np.maximum(0, base_predictions.mean(axis=0))
    upper = np.maximum(estimated, np.quantile(base_predictions, 0.9, axis=0)) + buffer_ml
    records = []
    for idx, mean, limit in zip(indices, estimated, upper):
        split = bool(limit > BATH_SINGLE_PORTION_ML)
        records.append({
            "id": rows[idx]["id"], "predicted_strip_ml": number(mean), "p90_strip_ml": number(limit),
            "bath_action": "portion_separately" if split else "combine_standard_batch",
            "prepared_strip_ml": int(np.ceil(limit / 5) * 5), "review": split,
        })

    return {
        "metrics": {"holdout_strip_mae": number(np.abs(held - volumes[validation]).mean()),
                    "holdout_buffer_coverage": number(np.mean(volumes[validation] <= held + buffer_ml))},
        "diagnostics": {"members": params.members, "calibration_buffer_ml": number(buffer_ml),
                        "single_portion_limit_ml": BATH_SINGLE_PORTION_ML,
                        "p90_strip_ml_method": "90th percentile of member estimates plus the calibration buffer",
                        "training_count": len(fit), "holdout_count": len(validation),
                        "release_source": "pending" if pending.size else "holdout"},
        "records": records,
    }
