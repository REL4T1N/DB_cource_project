"""ORM review cutover: deferred failures and pooled event context."""
import psycopg
from psycopg import sql
import pytest
from sqlalchemy import text

from app.schemas import DrivingLicenseRequest
from app.transactions import make_session_factory, operation
from app.verifications import submit_license
from test_administration import deployment, workspace
from test_verifications import decide, document, state, submit, user_audit


@pytest.mark.parametrize('command', ['submit', 'decide'])
def test_review_commit_failure_rolls_back_document_version_and_audit(workspace, command):
    ws = workspace
    if command == 'decide':
        submit(ws)
    before = state(ws)
    schema = sql.Identifier(ws.settings.schema)
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("""CREATE FUNCTION {}.fail_review_commit() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION USING ERRCODE='XX000',
            MESSAGE='private deferred audit failure'; END $$;
            CREATE CONSTRAINT TRIGGER fail_review_commit AFTER INSERT ON {}.audit_log
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {}.fail_review_commit();
            """).format(schema, schema, schema))
        try:
            response = (decide(ws, 1) if command == 'decide' else ws.client.put('/me/driving-license',
                        headers=ws.client_headers, json=document()))
            assert response.status_code == 500 and response.json() == {'code': 'INTERNAL_ERROR'}
            assert state(ws) == before
        finally:
            conn.execute(sql.SQL('DROP TRIGGER fail_review_commit ON {}.audit_log; '
                                 'DROP FUNCTION {}.fail_review_commit()').format(schema, schema))


def test_review_event_is_consumed_and_cannot_leak_after_commit_or_rollback(workspace):
    ws = workspace
    factory = make_session_factory(ws.settings)
    try:
        for fail in (True, False):
            before = state(ws)
            try:
                with operation(factory, ws.regular_id) as session:
                    submit_license(session, ws.regular_id, DrivingLicenseRequest.model_validate(document()))
                    assert session.scalar(text("SELECT nullif(current_setting('app.user_event',true),'')")) is None
                    if fail:
                        raise RuntimeError('rollback probe')
            except RuntimeError:
                assert fail and state(ws) == before
            with factory.begin() as session:
                assert session.scalar(text("SELECT nullif(current_setting('app.user_event',true),'')")) is None
                # Arbitrary/no-change user writes are outside the agreed audit scope.
                session.execute(text(f'UPDATE {ws.settings.schema}.users SET review_version=review_version '
                                     'WHERE id=:id'), {'id': ws.regular_id})
            assert len(user_audit(ws)) == (0 if fail else 1)
    finally:
        factory.kw['bind'].dispose()
