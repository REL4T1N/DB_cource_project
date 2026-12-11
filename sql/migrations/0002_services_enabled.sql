ALTER TABLE services ADD COLUMN enabled boolean NOT NULL DEFAULT true;

CREATE VIEW lock_services AS
    SELECT id, enabled, price, true AS lock_only FROM services;
