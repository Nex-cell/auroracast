"""MLflow as a library, without a tracking server.

Runs and the model registry live in a separate `mlflow` database in the same Postgres (created on first
use); model files go to MLFLOW_ARTIFACT_ROOT, in Docker the `mlflow_artifacts` volume at /app/mlartifacts.
MLFLOW_TRACKING_URI overrides the database. To browse runs from a laptop, open the SSH tunnel and run
`mlflow ui --backend-store-uri <same URI with localhost:15432>`.
"""

import os
from pathlib import Path

import mlflow
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from sqlalchemy.engine import URL

from auroracast.config import db_conninfo

EXPERIMENT = "auroracast"
CHAMPION = "champion"


def mlflow_db() -> str:
    return os.environ.get("MLFLOW_DB", "mlflow")


def ensure_database() -> None:
    """CREATE DATABASE cannot run in a transaction, hence autocommit."""
    with psycopg.connect(db_conninfo(), autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (mlflow_db(),)).fetchone() is None:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(mlflow_db())))


def tracking_uri() -> str:
    if uri := os.environ.get("MLFLOW_TRACKING_URI"):
        return uri
    info = conninfo_to_dict(db_conninfo())
    url = URL.create("postgresql+psycopg", username=info.get("user"), password=info.get("password"),
                     host=info.get("host"), port=int(info["port"]) if info.get("port") else None,
                     database=mlflow_db())
    return url.render_as_string(hide_password=False)


def artifact_root() -> Path:
    if root := os.environ.get("MLFLOW_ARTIFACT_ROOT"):
        return Path(root).resolve()
    docker = Path("/app/mlartifacts")
    return docker if docker.is_dir() else Path(__file__).resolve().parents[2] / "mlartifacts"


def setup() -> None:
    if "MLFLOW_TRACKING_URI" not in os.environ:
        ensure_database()
    uri = tracking_uri()
    mlflow.set_tracking_uri(uri)
    mlflow.set_registry_uri(uri)
    if mlflow.get_experiment_by_name(EXPERIMENT) is None:
        root = artifact_root()
        root.mkdir(parents=True, exist_ok=True)
        mlflow.create_experiment(EXPERIMENT, artifact_location=root.as_uri())
    mlflow.set_experiment(EXPERIMENT)
