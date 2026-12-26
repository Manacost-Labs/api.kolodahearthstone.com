BEGIN;
SET LOCAL lock_timeout = '4s';
-- Equivalent to min_mull_count=30. Preserve raw rows and the contract of the
-- existing view, including small samples and their explicit denominators.
CREATE VIEW hub.hsguru_mulligan_30plus AS
SELECT *
FROM hub.hsguru_mulligan_latest
WHERE mulligan_count >= 30;

COMMENT ON VIEW hub.hsguru_mulligan_30plus IS
  'Latest HSGuru rows with at least 30 mulligan observations. Drawn, kept and not-drawn metrics have separate sample sizes.';
GRANT SELECT ON hub.hsguru_mulligan_30plus TO hs_data_reader;
INSERT INTO platform.schema_migrations (version) VALUES ('026_hsguru_mulligan_30plus');
COMMIT;
