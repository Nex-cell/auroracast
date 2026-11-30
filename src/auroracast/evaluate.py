"""Scoring against both persistence baselines, the decision threshold, and storm-event hit rates.

`score` is used by training (validation) and by the CLI below. The CLI scores the current champion:

    python -m auroracast.evaluate                      # validation, any number of times
    python -m auroracast.evaluate --test               # the test years, once per model version
    python -m auroracast.evaluate --test --again "reason"   # a further test run, recorded with its reason

A test run tags the model version with `test_scored_at`, so every test evaluation stays visible.
"""

import argparse
import json
import logging
from datetime import datetime, timezone

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, precision_recall_curve

from auroracast.config import load_config

log = logging.getLogger(__name__)

INTERVAL = pd.Timedelta(hours=3)
METHODS = ("model", "lag1", "lag2")  # lag1 = last completed interval [t-3h, t), lag2 = [t-6h, t-3h)


# --- pure metric functions -----------------------------------------------------------------------

def choose_threshold(is_storm: np.ndarray, p_storm: np.ndarray, min_precision: float) -> dict:
    """Highest recall with precision >= min_precision (frozen rule). Falls back to the best F1 if no
    threshold reaches that precision, and reports rule_met = False."""
    precision, recall, thresholds = precision_recall_curve(is_storm, p_storm)
    precision, recall = precision[:-1], recall[:-1]  # the last point has no threshold
    ok = precision >= min_precision
    if ok.any():
        # highest recall; among equal recall the highest precision, then the highest threshold
        candidates = np.flatnonzero(ok & (recall == recall[ok].max()))
        best = candidates[precision[candidates] == precision[candidates].max()][-1]
        rule_met = True
    else:
        f1 = 2 * precision * recall / np.maximum(precision + recall, 1e-12)
        best = int(np.argmax(f1))
        rule_met = False
    return {"threshold": float(thresholds[best]), "recall": float(recall[best]),
            "precision": float(precision[best]), "rule_met": rule_met}


def storm_metrics(actual_storm: np.ndarray, predicted_storm: np.ndarray) -> dict:
    hits = int(np.sum(actual_storm & predicted_storm))
    n_actual, n_pred = int(actual_storm.sum()), int(predicted_storm.sum())
    return {"recall": hits / n_actual if n_actual else float("nan"),
            "precision": hits / n_pred if n_pred else float("nan")}


def storm_event_ids(kp: pd.Series, storm_kp: float, gap: pd.Timedelta) -> pd.Series:
    """Event number for every storm interval; storm intervals less than `gap` apart share an event."""
    storms = kp[kp >= storm_kp].sort_index()
    if storms.empty:
        return pd.Series(dtype=int)
    new_event = storms.index.to_series().diff() >= gap
    return pd.Series(new_event.cumsum().to_numpy(), index=storms.index)


def event_hits(event_ids: pd.Series, flagged: pd.Series) -> pd.DataFrame:
    """Per event: hit = any of its storm intervals was forecast as a storm; onset = its first one was."""
    hit = flagged.reindex(event_ids.index, fill_value=False).astype(bool).to_numpy()
    frame = pd.DataFrame({"event": event_ids.to_numpy(), "hit": hit})
    grouped = frame.groupby("event")["hit"]
    return pd.DataFrame({"hit": grouped.any(), "onset": grouped.first()})


def bootstrap_ci(values: np.ndarray, samples: int, seed: int, level: float = 0.95) -> tuple[float, float]:
    """Percentile interval of the mean, resampling whole events with replacement."""
    if len(values) == 0:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    means = rng.choice(values.astype(float), size=(samples, len(values)), replace=True).mean(axis=1)
    tail = (1 - level) / 2
    return float(np.quantile(means, tail)), float(np.quantile(means, 1 - tail))


# --- scoring a split -------------------------------------------------------------------------------

def score(rows: pd.DataFrame, kp_pred: np.ndarray, p_storm: np.ndarray, threshold: float | None,
          kp: pd.Series, years: list[int], cfg: dict) -> dict:
    """Model vs both persistence variants on the same issue times, plus storm events of the split years.

    rows: the split's issue_time and target. kp: all stored Kp (for persistence and events).
    """
    storm_kp = cfg["storm_kp"]
    t = pd.DatetimeIndex(rows["issue_time"])
    actual = rows["target"].to_numpy(dtype=float)
    preds = {
        "model": np.asarray(kp_pred, dtype=float),
        "lag1": kp.reindex(t - INTERVAL).to_numpy(dtype=float),
        "lag2": kp.reindex(t - 2 * INTERVAL).to_numpy(dtype=float),
    }
    model_storm = (np.asarray(p_storm) >= threshold) if threshold is not None else np.zeros(len(rows), bool)
    flags = {"model": model_storm, "lag1": preds["lag1"] >= storm_kp, "lag2": preds["lag2"] >= storm_kp}

    common = ~np.isnan(preds["lag1"]) & ~np.isnan(preds["lag2"])
    actual_storm = actual >= storm_kp
    out = {"rows": int(common.sum()), "storm_rows": int(actual_storm[common].sum()),
           "threshold": float(threshold) if threshold is not None else float("nan")}
    for m in METHODS:
        out[f"{m}_mae"] = float(np.mean(np.abs(actual[common] - preds[m][common])))
        for k, v in storm_metrics(actual_storm[common], flags[m][common]).items():
            out[f"{m}_{k}"] = v
    out["mae_vs_lag1_pct"] = 100 * (1 - out["model_mae"] / out["lag1_mae"])
    if actual_storm[common].any():
        out["model_pr_auc"] = float(average_precision_score(actual_storm[common], np.asarray(p_storm)[common]))

    # Storm events from all stored Kp in the split years: issue times without features count as misses.
    first, last = years
    in_years = kp[(kp.index.year >= first) & (kp.index.year <= last)]
    events = storm_event_ids(in_years, storm_kp, pd.Timedelta(hours=cfg["event_gap_hours"]))
    out["events"] = int(events.nunique())
    out["event_intervals_without_features"] = int((~events.index.isin(t)).sum())
    lag_flags = {m: pd.Series(kp.reindex(events.index - lag * INTERVAL).to_numpy() >= storm_kp, index=events.index)
                 for m, lag in (("lag1", 1), ("lag2", 2))}
    all_flags = {"model": pd.Series(model_storm, index=t), **lag_flags}
    for m in METHODS:
        per_event = event_hits(events, all_flags[m])
        for kind in ("hit", "onset"):
            values = per_event[kind].to_numpy()
            low, high = bootstrap_ci(values, cfg["bootstrap_samples"], cfg["seed"])
            out[f"{m}_event_{kind}s"] = int(values.sum())
            out[f"{m}_event_{kind}_rate"] = float(values.mean()) if len(values) else float("nan")
            out[f"{m}_event_{kind}_rate_ci_low"], out[f"{m}_event_{kind}_rate_ci_high"] = low, high
    return out


def report(metrics: dict, split_name: str) -> str:
    """Plain-text summary for the log."""
    m = metrics
    lines = [f"{split_name}: {m['rows']} issue times, {m['storm_rows']} storm intervals, {m['events']} storm events "
             f"({m['event_intervals_without_features']} storm intervals without features)",
             f"threshold {m['threshold']:.3f}"]
    for name in METHODS:
        lines.append(
            f"  {name:5s}  MAE {m[f'{name}_mae']:.3f}  recall {m[f'{name}_recall']:.3f}  "
            f"precision {m[f'{name}_precision']:.3f}  events hit {m[f'{name}_event_hits']}/{m['events']} "
            f"({m[f'{name}_event_hit_rate_ci_low']:.2f}-{m[f'{name}_event_hit_rate_ci_high']:.2f})  "
            f"onsets {m[f'{name}_event_onsets']}/{m['events']}")
    lines.append(f"  model MAE vs lag1: {m['mae_vs_lag1_pct']:+.1f} %  (target >= 10 %, stretch >= 15 %)")
    return "\n".join(lines)


def finite(metrics: dict) -> dict:
    return {k: float(v) for k, v in metrics.items() if isinstance(v, (int, float)) and np.isfinite(v)}


# --- CLI: score the champion -------------------------------------------------------------------------

def run(split_name: str, again: str | None = None, cfg: dict | None = None) -> dict:
    import mlflow
    from mlflow import MlflowClient

    from auroracast import tracking
    from auroracast.dataset import features_of, load_dataset, load_kp_series, split
    from auroracast.db import connect

    cfg = cfg or load_config("model.yaml")
    tracking.setup()
    client = MlflowClient()
    name = cfg["registered_model"]
    version = client.get_model_version_by_alias(name, tracking.CHAMPION)
    if split_name == "test" and version.tags.get("test_scored_at") and not again:
        raise SystemExit(f"{name} v{version.version} was already scored on test at "
                         f"{version.tags['test_scored_at']}; use --again REASON to run it again on record")

    model = mlflow.pyfunc.load_model(f"models:/{name}@{tracking.CHAMPION}")
    forecaster = model.unwrap_python_model()
    with connect() as conn:
        data, kp = load_dataset(conn), load_kp_series(conn)
    rows = split(data, cfg)[split_name]
    out = model.predict(features_of(rows))
    metrics = score(rows, out["kp_pred"].to_numpy(), out["p_storm"].to_numpy(), forecaster.threshold,
                    kp, cfg["split"][split_name], cfg)

    with mlflow.start_run(run_name=f"{split_name} evaluation v{version.version}"):
        mlflow.set_tags({"kind": "evaluation", "split": split_name, "model_version": version.version,
                         "again_reason": again or ""})
        mlflow.log_metrics({f"{split_name}_{k}": v for k, v in finite(metrics).items()})
        mlflow.log_dict(metrics, f"{split_name}_metrics.json")
    if split_name == "test":
        client.set_model_version_tag(name, version.version, "test_scored_at",
                                     datetime.now(timezone.utc).isoformat(timespec="seconds"))
    log.info("champion v%s\n%s", version.version, report(metrics, split_name))
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--test", action="store_true", help="score the test years (once per model version)")
    parser.add_argument("--again", metavar="REASON", help="allow a further test run, recorded with this reason")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    metrics = run("test" if args.test else "validation", again=args.again)
    print(json.dumps(finite(metrics), indent=2))


if __name__ == "__main__":
    main()
