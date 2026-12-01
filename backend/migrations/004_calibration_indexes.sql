CREATE INDEX calibration_cup_window ON calibration_records (cup_id, error_window_start, error_window_end);
CREATE INDEX calibration_recent ON calibration_records (created_at DESC, id DESC);
CREATE INDEX quarantine_dataset ON quarantined_observations (dataset_id);
CREATE INDEX quarantine_calibration ON quarantined_observations (calibration_id);
CREATE INDEX release_claims_run ON release_claims (run_id, claimed_at DESC);
