"""The registered model: Kp regressor + storm classifier + the validation threshold, as one MLflow pyfunc."""

import mlflow.pyfunc
import numpy as np
import pandas as pd


class KpForecaster(mlflow.pyfunc.PythonModel):
    """predict(features) -> kp_pred (0-9), p_storm = P(Kp >= 5), storm = p_storm >= threshold."""

    def __init__(self, regressor, classifier, threshold: float | None, feature_columns: tuple[str, ...]):
        self.regressor = regressor
        self.classifier = classifier
        self.threshold = threshold
        self.feature_columns = tuple(feature_columns)

    # No type hints on purpose: MLflow 3 would derive input validation from them.
    def predict(self, context, model_input, params=None):
        X = model_input[list(self.feature_columns)].astype(float)
        kp = np.clip(self.regressor.predict(X), 0.0, 9.0)
        p_storm = self.classifier.predict_proba(X)[:, 1]
        storm = p_storm >= self.threshold if self.threshold is not None else np.zeros(len(X), dtype=bool)
        return pd.DataFrame({"kp_pred": kp, "p_storm": p_storm, "storm": storm}, index=model_input.index)
