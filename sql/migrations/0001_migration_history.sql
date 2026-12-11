-- Independent completion witness. Its comment records applied SQL checksums,
-- ordered schema versions, ACL versions and the schema covered by the last ACL.
-- The installer writes the comment and ledger in the same transaction.
ALTER TABLE users ADD CONSTRAINT migration_history_v1_installed CHECK (id IS NOT NULL);
