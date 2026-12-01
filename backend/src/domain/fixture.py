"""Sample observations for the documented workflow."""
import numpy as np


def observation(i, rng):
    area = rng.uniform(400, 4800)
    residue = rng.uniform(0, 76)
    dry = rng.uniform(3, 140)
    volume = 20 + 0.038 * area + 0.027 * residue ** 2 + 0.72 * np.sqrt(dry) + 21 * np.sqrt(dry / 100)
    volume += rng.normal(0, 7)
    observed = int(i % 6 != 0)
    return {"mesh_area_cm2": area, "residue_pct": residue, "dry_minutes": dry,
            "strip_ml": volume if observed else 0.0, "observed": observed}


def sample_rows():
    rng = np.random.default_rng(764)
    rows = []
    for i in range(180):
        fields = observation(i, rng)
        values = {key: value.item() if isinstance(value, np.generic) else value for key, value in fields.items()}
        rows.append({"id": f"screenprin-{i + 1:03d}", **values})
    return rows
