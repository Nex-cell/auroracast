# Decisions

Choices that changed or extended the proposal, newest first. The proposal fixes the target, baseline, data
sources, leakage rules and FTI structure, and allows tools, schedules and the provider to change with
justification.

## 2026-12-03: Score the test years once and report the result as it is

- **Decision:** the champion was scored on 2024-2025 once, after validation. `evaluate.py --test` tags the
  model version, and a second run needs `--again "reason"`, which is recorded in MLflow. The decision threshold
  (0.851, set on validation) was not moved after the test result.
- **Why:** the targets were frozen before the test years were scored. Tuning after seeing them would turn the
  test set into a second validation set.
- **Result:** MAE 0.480 vs 0.669 for the baseline (-28.2 %, target and stretch met). Storm recall 0.813 at
  precision 0.524 vs 0.591 / 0.594, so the storm criterion is not met: precision is below the baseline's. The
  test years have about three times the storm rate of validation, which helps persistence.
- **Also reported:** storm onsets (the first interval of each event flagged). Persistence can never catch an
  onset, so hit rates alone flatter it.

## 2026-11-30: The VM database is the system of record, and training runs there

- **Decision:** all data, features, MLflow runs and models live on the VM. Training runs next to the database
  through Docker Compose. Tiger Cloud stays a backup of the live polls only.
- **Why:** editorial point E2 asked for one store the training job can reach. Running training on the VM needs
  no public database URL, and everything except the live RTSW history can be rebuilt from public sources.

## 2026-11-30: MLflow as a library, with its backend in the same Postgres

- **Decision:** MLflow tracks runs in an `mlflow` database in the existing Postgres, with model files on the
  `mlflow_artifacts` Docker volume. No tracking server runs; `mlflow ui` is started from the laptop through the
  SSH tunnel when needed. The image uses `mlflow-skinny`. A new model becomes `champion` (a registry alias)
  only if its validation MAE beats the current champion's.
- **Why:** this keeps the core at three services, as decided on 2026-10-14, while still giving a run history
  and a model registry.
- **Cost:** the setup needs SQLAlchemy, alembic and libgomp1 in the image, which makes it larger.

## 2026-11-30: Which Kp counts as published at t

- **Decision:** from 2026-11-01, the Kp known at `t` is the latest revision in `kp_revisions` with
  `seen_at < t`. Before that, an interval counts as published 1.5 h after it starts
  (`config/features.yaml`). The frozen baseline stays as it is.
- **Why:** the VM's hourly polls from 6 to 30 Nov showed every interval first seen 1.28 h after it started, so
  a value for `[t-3h, t)` was visible at all 191 issue times. The 1.5 h rule is that measurement rounded up.
  This replaces the accepted risk in the 2026-11-05 entry: the baseline does not ignore the delay.
- **Remaining skew:** at `t` the live value is preliminary, while history uses the definitive one.

## 2026-11-30: One feature module and a feature table without labels

- **Decision:** `features.py` computes features for OMNI history and live RTSW with the same code. Both
  sources are aligned to measurement time at L1, windows of 60 and 180 min end 5 min before `t`, and a
  statistic needs at least 50 % coverage. Rows are stored in `features`, keyed by `(issue_time,
  wind_source)`. The label is joined only when a training set is built.
- **Why:** one code path for training and serving avoids train/serve skew from code (editorial point E1).
  Keeping both sources side by side lets OMNI and RTSW be compared on the same issue times (B2). Without a
  stored label, a feature row cannot leak it.

## 2026-11-30: First model

- **Decision:** a LightGBM regressor (L1 loss) for Kp and a LightGBM classifier with balanced class weights
  for storms. Train 1998-2019, validation 2020-2023 with a 24 h purge; validation is used for early stopping,
  the decision threshold and the champion choice. Settings are in `config/model.yaml`, with a fixed seed.
- **Why:** the project is graded on the pipeline, so a simple, well-understood model comes first.

## 2026-11-30: Remove the reviews from the repository history

- **Decision:** the review PDFs were removed from every commit with `git filter-repo` and force-pushed. Their
  file patterns are in `.gitignore`.
- **Why:** editorial point E5 asked for them to be out of the public repository.
- **Cost:** every commit ID changed. The MS3 summary maps the IDs cited in the MS2 summary to the new ones.

## 2026-12-03: Tests in CI and a pip lockfile

- **Decision:** `.github/workflows/tests.yml` runs pytest on every push. `requirements.lock` is a `pip freeze`
  of the image that trained champion v1; the Dockerfile and CI install `requirements*.txt` with it as a
  constraints file (`-c`), so both get the same versions.
- **Why:** editorial point E3. Freezing the running image pins exactly the versions behind the current model.
- **Rejected for now:** switching to uv (`uv lock`). It would re-resolve the dependencies, change the
  Dockerfile, CI and setup steps on the day of a deadline, and add no pipeline function. It can be revisited later.
- **To update:** change `requirements.txt`, rebuild the image without `-c`, then
  `docker compose run --rm -T rtsw-collector pip freeze > requirements.lock`.

## 2026-11-05: Freeze targets against the stronger persistence baseline

- **Decision:** the baseline is persistence on the last completed interval. The proposal's recall >= 0.50 at
  precision >= 0.40 stays only as a floor, and the model must also match the baseline. The full rules are in
  the [README](../README.md).
- **Why:** on 1998-2023 this variant scores MAE 0.627 and storm recall and precision of 0.52. "Last published"
  scores MAE 0.806, so 10 % below it would be worse than simply using the last completed interval. The
  proposal's storm target is also weaker than persistence. This follows feedback item A1.
- **Accepted risk:** the baseline ignores the GFZ publication delay, while model features may not. The first
  EDA also shows solar wind barely tracks the change in Kp, so the 10 % target may not be reached.

## 2026-11-05: Infomaniak VM as the host

- **Decision:** an Infomaniak Ubuntu VM on free credits runs TimescaleDB, the backfills and the live polls.
- **Why:** feedback item A4 asked for a decided provider. A negotiated server deal did not work out, and free
  credits were the planned fallback. Docker Compose keeps a later move cheap.
- **Details:** Postgres is not exposed to the internet and is reached through an SSH tunnel. Database files sit
  on an external volume through `TIMESCALE_DATA_PATH`.
- **Backup:** GitHub Actions and Tiger Cloud keep running alongside the VM.

## 2026-11-05: Load history directly into the VM database

- **Decision:** OMNI and historical Kp live on the VM, never on a free hosted tier. OMNI is stored in typed
  columns without the original record, and minutes with no measurements are skipped.
- **Why:** about 13 million rows before 2024 would not fit a 750 MB cap, and the files can be downloaded again
  at any time. Live RTSW keeps its full record because it cannot be fetched again.

## 2026-10-31: Record every Kp revision

- **Decision:** the live Kp poll appends each observed change to `kp_revisions` with the time it was seen.
- **Why:** GFZ's API gives no publication time, and it can publish a preliminary value while an interval is
  still running. The history of changes is what shows which Kp was known at `t` (leakage rule 3).
- **Limitation:** only observed from 2026-10-31. Earlier publication times are lost, and the backfill has
  definitive values only.

## 2026-10-15: Tiger Cloud and GitHub Actions as temporary persistent storage

- **Decision:** poll hourly from GitHub Actions into Tiger Cloud's free TimescaleDB until a VM exists.
- **Why:** feedback item E1 asked for the poller to run now, with persistent storage from the first run. The
  VM was not ready, and the laptop collector stops whenever the laptop is off, while missed RTSW data cannot be
  recovered. Tiger offers full TimescaleDB, the same as the target stack.
- **Rejected:**
  - Neon: reduced TimescaleDB, without compression or continuous aggregates.
  - Supabase: TimescaleDB deprecated on Postgres 17.
  - JSON snapshots as workflow artifacts: kept for at most 90 days and need a later import.
- **Limits:** 750 MB, read-only when full, about 3 months at the measured ~7.7 MiB per day, and free services
  are in beta. Runs are often late, which is harmless because each one fetches the full ~24 h window.

## 2026-10-14: Store all spacecraft, filter later

- **Decision:** RTSW rows from every spacecraft are stored with their `active` flag, and upserts on
  `(time_tag, source)` make repeated polls safe. The feature code will filter to the active spacecraft.
- **Why:** this keeps the record of which spacecraft was active and lets validation change later.

## 2026-10-14: Simpler core stack

- **Decision:** the core is TimescaleDB, a cron scheduler and Streamlit, with MLflow used as a library. Airflow
  and an MLflow server move to stretch.
- **Why:** feedback item A4 named four long-running services as the main risk for a solo project. The pipelines
  are plain Python, so Airflow can still be added later without rewriting them.
- **Status:** the single cron container is not built yet. Today the collector loops by itself and Kp uses the
  VM's crontab. MLflow, Streamlit and the rest of the pipeline are still to come.
