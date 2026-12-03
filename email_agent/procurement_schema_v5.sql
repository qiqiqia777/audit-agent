-- Old rows keep unknown timing rather than fabricated historical measurements.
ALTER TABLE inbound_events ADD COLUMN first_attempt_at DOUBLE PRECISION;
ALTER TABLE inbound_events ADD COLUMN completed_at DOUBLE PRECISION;
UPDATE procurement_schema_version SET version=5;
