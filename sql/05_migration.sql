-- v2: PostgreSQL backfills existing service records with true.
ALTER TABLE services ADD COLUMN enabled boolean NOT NULL DEFAULT true;
