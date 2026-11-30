-- Feature table: one row per issue time t (00, 03, ..., 21 UTC) and solar-wind source.
-- History is computed from OMNI ('omni'), live runs from RTSW ('rtsw'); where both exist the two rows
-- can be compared directly (train/serve skew). Every value uses only data available before t.
-- The label (Kp of [t, t+3h)) is deliberately NOT stored here; training joins it from `kp`.
-- Columns must match FEATURE_COLUMNS in src/auroracast/features.py (checked by a test).

CREATE TABLE IF NOT EXISTS features (
    issue_time        TIMESTAMPTZ NOT NULL,
    wind_source       TEXT        NOT NULL CHECK (wind_source IN ('omni', 'rtsw')),
    feature_version   SMALLINT    NOT NULL,
    computed_at       TIMESTAMPTZ NOT NULL DEFAULT now(),

    v_mean_60m        DOUBLE PRECISION,
    v_max_60m         DOUBLE PRECISION,
    n_mean_60m        DOUBLE PRECISION,
    bz_mean_60m       DOUBLE PRECISION,
    bz_min_60m        DOUBLE PRECISION,
    bt_mean_60m       DOUBLE PRECISION,
    ey_mean_60m       DOUBLE PRECISION,
    ey_max_60m        DOUBLE PRECISION,
    bz_south_frac_60m DOUBLE PRECISION,
    cov_plasma_60m    DOUBLE PRECISION,
    cov_imf_60m       DOUBLE PRECISION,

    v_mean_180m        DOUBLE PRECISION,
    v_max_180m         DOUBLE PRECISION,
    n_mean_180m        DOUBLE PRECISION,
    bz_mean_180m       DOUBLE PRECISION,
    bz_min_180m        DOUBLE PRECISION,
    bt_mean_180m       DOUBLE PRECISION,
    ey_mean_180m       DOUBLE PRECISION,
    ey_max_180m        DOUBLE PRECISION,
    bz_south_frac_180m DOUBLE PRECISION,
    cov_plasma_180m    DOUBLE PRECISION,
    cov_imf_180m       DOUBLE PRECISION,

    kp_last           DOUBLE PRECISION,
    kp_last_age_h     DOUBLE PRECISION,
    kp_max_24h        DOUBLE PRECISION,
    kp_mean_24h       DOUBLE PRECISION,

    ut_sin            DOUBLE PRECISION,
    ut_cos            DOUBLE PRECISION,
    doy_sin           DOUBLE PRECISION,
    doy_cos           DOUBLE PRECISION,

    PRIMARY KEY (issue_time, wind_source)
);
