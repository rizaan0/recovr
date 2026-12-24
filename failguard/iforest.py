"""Per-service Isolation Forest. The score is a ranking signal, not a probability.

scikit-learn is the preferred library, but this host's Application Control policy
blocks its native DLL. The detector below is the same Isolation Forest method:
random splits, path length, and a contamination cutoff fitted on warmup scores.
"""

from __future__ import annotations

import math
import random

from failguard.features import vector

EULER = 0.5772156649


class IsolationForestBook:
    def __init__(self, config: dict) -> None:
        self.config = config["isolation_forest"]
        self.models: dict[str, dict] = {}

    def fit(self, service: str, samples: list[dict]) -> bool:
        if not self.config.get("enabled"):
            return False
        rows = [vector(sample) for sample in samples]
        rows = [row for row in rows if row is not None]
        if len(rows) < int(self.config["min_train_samples"]):
            return False
        rng = random.Random(int(self.config["random_state"]))
        sample_size = min(256, len(rows))
        max_depth = max(1, math.ceil(math.log2(sample_size)))
        trees = [
            _build_tree(_subsample(rows, sample_size, rng), 0, max_depth, rng)
            for _ in range(int(self.config["n_estimators"]))
        ]
        model = {"trees": trees, "sample_size": sample_size}
        scores = [_anomaly_score(model, row) for row in rows]
        cutoff = _quantile(scores, 1.0 - float(self.config["contamination"]))
        model["cutoff"] = cutoff
        self.models[service] = model
        return True

    def score(self, service: str, features: dict) -> dict | None:
        model = self.models.get(service)
        row = vector(features)
        if model is None or row is None:
            return None
        value = _anomaly_score(model, row)
        flagged = value >= model["cutoff"]
        return {
            "service": service,
            "signal": "multivariate",
            "detector": "isolation_forest",
            "observed_value": value,
            "unit": "isolation_score",
            "baseline": model["cutoff"],
            "score_is_probability": False,
            "flagged": flagged,
            "reason": (
                f"Isolation Forest score {value:.3f} is treated as a ranking signal, "
                "not a probability"
            ),
            "features": {
                "cpu_percent": features.get("cpu_percent"),
                "memory_rss_bytes": features.get("memory_rss_bytes"),
                "latency_ms": features.get("latency_ms"),
                "error_rate": features.get("error_rate"),
                "request_delta": features.get("request_delta"),
            },
        }


def _subsample(rows: list[list[float]], size: int, rng: random.Random) -> list[list[float]]:
    if len(rows) <= size:
        return [list(row) for row in rows]
    return [list(row) for row in rng.sample(rows, size)]


def _build_tree(rows: list[list[float]], depth: int, max_depth: int, rng: random.Random) -> dict:
    if depth >= max_depth or len(rows) <= 1:
        return {"size": len(rows)}
    width = len(rows[0])
    features = list(range(width))
    rng.shuffle(features)
    for feature in features:
        values = [row[feature] for row in rows]
        low, high = min(values), max(values)
        if low == high:
            continue
        threshold = rng.uniform(low, high)
        left = [row for row in rows if row[feature] < threshold]
        right = [row for row in rows if row[feature] >= threshold]
        if not left or not right:
            continue
        return {
            "feature": feature,
            "threshold": threshold,
            "left": _build_tree(left, depth + 1, max_depth, rng),
            "right": _build_tree(right, depth + 1, max_depth, rng),
        }
    return {"size": len(rows)}


def _path_length(node: dict, row: list[float], depth: int) -> float:
    if "feature" not in node:
        return depth + _average_path(node["size"])
    branch = "left" if row[node["feature"]] < node["threshold"] else "right"
    return _path_length(node[branch], row, depth + 1)


def _average_path(size: int) -> float:
    if size <= 1:
        return 0.0
    return 2.0 * (math.log(size - 1) + EULER) - 2.0 * (size - 1) / size


def _anomaly_score(model: dict, row: list[float]) -> float:
    paths = [_path_length(tree, row, 0) for tree in model["trees"]]
    normalizer = _average_path(model["sample_size"]) or 1.0
    return 2 ** (-(sum(paths) / len(paths)) / normalizer)


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 1.0
    index = min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))
    return ordered[index]
