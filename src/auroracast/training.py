"""Training pipeline: point-in-time data -> LightGBM regressor + storm classifier -> validation -> MLflow.

The new model version becomes champion only if its validation MAE beats the current champion's.
The test years are never touched here; `python -m auroracast.evaluate --test` scores them separately.

Usage:
    python -m auroracast.training
"""

import logging
from datetime import datetime, timezone
from pathlib import Path

import lightgbm as lgb
import mlflow
import numpy as np
from mlflow import MlflowClient
from mlflow.exceptions import MlflowException

from auroracast import tracking
from auroracast.config import load_config
from auroracast.dataset import features_of, load_dataset, load_kp_series, split
from auroracast.db import connect
from auroracast.evaluate import choose_threshold, finite, report, score
from auroracast.features import FEATURE_COLUMNS, FEATURE_VERSION
from auroracast.model import KpForecaster

log = logging.getLogger(__name__)

REQUIREMENTS = Path(__file__).resolve().parents[2] / "requirements.txt"


def train_models(train, val, cfg: dict):
    """Fit both models with early stopping on validation."""
    X_tr, X_val = features_of(train), features_of(val)
    y_tr, y_val = train["target"].to_numpy(), val["target"].to_numpy()
    storm_tr, storm_val = y_tr >= cfg["storm_kp"], y_val >= cfg["storm_kp"]
    common = {"random_state": cfg["seed"], "verbose": -1}
    stop = [lgb.early_stopping(cfg["early_stopping_rounds"], verbose=False)]

    # One metric per model, so early stopping watches exactly that one.
    regressor = lgb.LGBMRegressor(**cfg["regressor"], metric="l1", **common)
    regressor.fit(X_tr, y_tr, eval_set=[(X_val, y_val)], callbacks=stop)
    classifier = lgb.LGBMClassifier(**cfg["classifier"], metric="average_precision", **common)
    classifier.fit(X_tr, storm_tr, eval_set=[(X_val, storm_val)], callbacks=stop)
    return regressor, classifier


def current_champion_mae(client: MlflowClient, name: str) -> tuple[str | None, float]:
    try:
        version = client.get_model_version_by_alias(name, tracking.CHAMPION)
    except MlflowException:
        return None, float("inf")
    mae = client.get_run(version.run_id).data.metrics.get("val_model_mae", float("inf"))
    return version.version, mae


def run(cfg: dict | None = None) -> dict:
    cfg = cfg or load_config("model.yaml")
    with connect() as conn:
        data, kp = load_dataset(conn), load_kp_series(conn)
    parts = split(data, cfg)
    train, val = parts["train"], parts["validation"]
    log.info("rows: train %d, validation %d (test %d, not used here)", len(train), len(val), len(parts["test"]))

    regressor, classifier = train_models(train, val, cfg)
    X_val = features_of(val)
    kp_pred = np.clip(regressor.predict(X_val), 0, 9)
    p_storm = classifier.predict_proba(X_val)[:, 1]
    chosen = choose_threshold(val["target"].to_numpy() >= cfg["storm_kp"], p_storm, cfg["min_precision"])
    if not chosen["rule_met"]:
        log.warning("no threshold reaches precision %.2f on validation; using best F1", cfg["min_precision"])
    metrics = score(val, kp_pred, p_storm, chosen["threshold"], kp, cfg["split"]["validation"], cfg)
    log.info("\n%s", report(metrics, "validation"))

    tracking.setup()
    client = MlflowClient()
    name = cfg["registered_model"]
    with mlflow.start_run(run_name=f"train {datetime.now(timezone.utc):%Y-%m-%d %H:%M}") as active:
        mlflow.set_tags({"kind": "training", "threshold_rule_met": str(chosen["rule_met"])})
        mlflow.log_params({
            "feature_version": FEATURE_VERSION, "n_features": len(FEATURE_COLUMNS), "seed": cfg["seed"],
            "train_years": cfg["split"]["train"], "validation_years": cfg["split"]["validation"],
            "purge_hours": cfg["split"]["purge_hours"], "rows_train": len(train), "rows_validation": len(val),
            "regressor_best_iteration": regressor.best_iteration_,
            "classifier_best_iteration": classifier.best_iteration_,
            **{f"regressor_{k}": v for k, v in cfg["regressor"].items()},
            **{f"classifier_{k}": v for k, v in cfg["classifier"].items()},
        })
        mlflow.log_metrics({f"val_{k}": v for k, v in finite(metrics).items()})
        mlflow.log_dict(metrics, "validation_metrics.json")
        importance = dict(zip(FEATURE_COLUMNS, map(int, regressor.booster_.feature_importance("gain"))))
        mlflow.log_dict(importance, "regressor_importance_gain.json")

        forecaster = KpForecaster(regressor, classifier, chosen["threshold"], FEATURE_COLUMNS)
        info = mlflow.pyfunc.log_model(name="model", python_model=forecaster, registered_model_name=name,
                                       pip_requirements=str(REQUIREMENTS))
        new_version = str(info.registered_model_version)

        old_version, old_mae = current_champion_mae(client, name)
        promoted = metrics["model_mae"] < old_mae
        if promoted:
            client.set_registered_model_alias(name, tracking.CHAMPION, new_version)
        mlflow.set_tags({"promoted": str(promoted), "model_version": new_version})
        log.info("registered %s v%s (validation MAE %.3f); champion was v%s (%.3f) -> %s",
                 name, new_version, metrics["model_mae"], old_version, old_mae,
                 f"v{new_version} is champion" if promoted else "champion unchanged")
        metrics["run_id"] = active.info.run_id
    return metrics


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    run()


if __name__ == "__main__":
    main()
