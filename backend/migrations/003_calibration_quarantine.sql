-- Late calibration findings for the measuring cups, the observations traced as
-- misread through cup + usage window, and downstream handoff claims.
CREATE TABLE calibration_records (
    id uuid PRIMARY KEY,
    cup_id text NOT NULL,
    error_window_start timestamptz NOT NULL,
    error_window_end timestamptz NOT NULL,
    finding text NOT NULL CHECK (char_length(finding) BETWEEN 8 AND 600),
    recorded_by uuid REFERENCES users(id),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (error_window_start < error_window_end),
    UNIQUE (cup_id, error_window_start, error_window_end)
);
CREATE TABLE quarantined_observations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    calibration_id uuid NOT NULL REFERENCES calibration_records(id),
    dataset_id uuid NOT NULL REFERENCES datasets(id),
    observation_id text NOT NULL,
    observed smallint NOT NULL CHECK (observed IN (0, 1)),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (calibration_id, dataset_id, observation_id)
);
CREATE TABLE release_claims (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES runs(id),
    item_id text NOT NULL,
    claimant text NOT NULL CHECK (char_length(claimant) BETWEEN 1 AND 96),
    request_key text,
    snapshot jsonb NOT NULL,
    claimed_at timestamptz NOT NULL DEFAULT now(),
    -- A retry carrying the same idempotency key must never register twice.
    UNIQUE (run_id, request_key),
    -- One handoff item is handed out at most once per release.
    UNIQUE (run_id, item_id)
);
