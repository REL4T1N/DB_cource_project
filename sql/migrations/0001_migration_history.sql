ALTER TABLE users ADD CONSTRAINT migration_history_v1_installed CHECK (id IS NOT NULL);
