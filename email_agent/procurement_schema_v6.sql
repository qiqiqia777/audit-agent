-- Keep one scheduler. Historical events have no model intake execution.
ALTER TABLE inbound_events ADD COLUMN IF NOT EXISTS intake_record TEXT;
UPDATE procurement_schema_version SET version=6;
