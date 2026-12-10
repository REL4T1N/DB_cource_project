"""Phase 5: ORM offers, real lock ordering, commit failures and Unicode."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from uuid import uuid4

import psycopg
from psycopg import sql
import pytest
from sqlalchemy import event

from app.promocodes import PromoRequest
from app.offer_operations import Offers
from app.offers import ServiceRequest
from app.promocode_operations import Promocodes
from app.transactions import make_session_factory
from scripts.manage_db import OWNER, ROOT, prepare_database
from scripts.legacy_schema import FUNCTION_UPDATES, MIGRATIONS
from test_administration import deployment, workspace
from test_promocodes_api import assign, create, data
from test_rentals_api import db, fleet, start
from test_verifications import wait_for_lock


@pytest.mark.parametrize('collection', ['tariffs', 'services', 'promocodes'])
@pytest.mark.parametrize('first', ['edit', 'start'])
def test_price_edit_and_start_serialize_and_keep_replay(fleet, collection, first):
    ws = fleet
    promo = create(ws)
    assert assign(ws, promo).status_code == 201
    entry_id = {'tariffs': ws.tariffs[0], 'services': ws.services[1], 'promocodes': promo['id']}[collection]
    changes = {'tariffs': {'unit_rate': '20.00'}, 'services': {'price': '70.00'},
               'promocodes': {'percent': '100.00'}}[collection]
    key = uuid4()
    calls = {
        'edit': lambda: ws.client.patch(f'/admin/{collection}/{entry_id}', headers=ws.headers, json=changes),
        'start': lambda: start(ws, key=key, service_ids=[ws.services[1]], promo_code=promo['code']),
    }
    second = 'start' if first == 'edit' else 'edit'
    with psycopg.connect() as blocker, ThreadPoolExecutor(max_workers=2) as pool:
        blocker.execute(sql.SQL('SELECT id FROM {}.{} WHERE id=%s FOR UPDATE').format(
            sql.Identifier(ws.settings.schema), sql.Identifier(collection)), (entry_id,))
        try:
            winning = pool.submit(calls[first])
            wait_for_lock(ws.settings, collection if first == 'edit' else 'lock_' + collection)
            waiting = pool.submit(calls[second])
            wait_for_lock(ws.settings, '', waiters=2)
        finally:
            blocker.commit()
        results = {first: winning.result(timeout=10), second: waiting.result(timeout=10)}
    assert results['edit'].status_code == 200, results['edit'].text
    assert results['start'].status_code == 201, results['start'].text
    trip = results['start'].json()
    assert trip['unit_rate'] == ('20.00' if first == 'edit' and collection == 'tariffs' else '9.99')
    assert trip['service_snapshots'] == [{'service_id': ws.services[1],
        'unit_price': '70.00' if first == 'edit' and collection == 'services' else '50.00'}]
    assert trip['discount_pct'] == ('100.00' if first == 'edit' and collection == 'promocodes' else '50.00')
    assert calls['start']().json() == trip


@pytest.mark.parametrize('text', ['  Straße  ', '\tıİß\u00a0', ' е\u0308ж ', 'ЁЖ', 'A_%'])
def test_unicode_api_then_postgres_normalization_search_and_uniqueness(workspace, text):
    ws = workspace
    offer = ws.client.post('/admin/services', headers=ws.headers, json={'name': text, 'price': '0.00'})
    assert offer.status_code == 201, offer.text
    expected_name = db(ws, 'SELECT btrim(%s)', (text.strip(),))[0][0]
    assert offer.json()['name'] == expected_name
    assert ws.client.post('/admin/services', headers=ws.headers,
        json={'name': text, 'price': '1.00'}).json() == {'code': 'RESOURCE_EXISTS'}
    search = text.strip().lower()
    expected = db(ws, 'SELECT count(*) FROM services WHERE strpos(lower(name),lower(%s))>0', (search,))[0][0]
    for path, headers in (('/admin/services', ws.headers), ('/services', ws.client_headers)):
        result = ws.client.get(path, headers=headers, params={'name': search}).json()
        assert result['total'] == expected
    promo = create(ws, code=text)
    expected_code = db(ws, 'SELECT upper(btrim(%s))', (text.strip().upper(),))[0][0]
    assert promo['code'] == expected_code
    assert ws.client.post('/admin/promocodes', headers=ws.headers,
        json=data(code=text)).json() == {'code': 'RESOURCE_EXISTS'}
    assert ws.client.get('/admin/promocodes', headers=ws.headers,
        params={'code': text}).json()['items'] == [promo]


def test_orm_promo_uses_database_case_rules_without_http_preprocessing(workspace):
    ws = workspace
    body = PromoRequest.model_validate(data())
    # The service sees raw text from non-HTTP callers; PostgreSQL upper differs from Python.
    body.code = ' ßıİ '
    result = ws.client.app.state.promocodes.save(ws.admin_id, body)
    assert result['code'] == db(ws, 'SELECT upper(btrim(%s))', (body.code,))[0][0]


@pytest.mark.parametrize('collection', ['tariffs', 'services', 'promocodes', 'user_promocodes'])
def test_deferred_commit_failure_rolls_back_offer_or_assignment(workspace, collection):
    ws = workspace
    promo = create(ws)
    schema = sql.Identifier(ws.settings.schema)
    with psycopg.connect(autocommit=True) as conn:
        conn.execute(sql.SQL("""CREATE FUNCTION {}.fail_offer_commit() RETURNS trigger LANGUAGE plpgsql
            AS $$ BEGIN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='private commit failure'; END $$;
            CREATE CONSTRAINT TRIGGER fail_offer_commit AFTER INSERT ON {}.{}
            DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {}.fail_offer_commit();""").format(
                schema, schema, sql.Identifier(collection), schema))
        before = db(ws, sql.SQL('SELECT to_jsonb(t) FROM {} t ORDER BY 1').format(sql.Identifier(collection)))
        try:
            if collection == 'user_promocodes':
                response = assign(ws, promo)
            else:
                body = {'tariffs': {'name': 'Fail', 'billing_mode': 'km', 'unit_rate': '10.00'},
                        'services': {'name': 'Fail', 'price': '0.00'},
                        'promocodes': data(code='FAIL')}[collection]
                response = ws.client.post('/admin/' + collection, headers=ws.headers, json=body)
            assert response.status_code == 500 and response.json() == {'code': 'INTERNAL_ERROR'}
            assert db(ws, sql.SQL('SELECT to_jsonb(t) FROM {} t ORDER BY 1').format(sql.Identifier(collection))) == before
        finally:
            conn.execute(sql.SQL('DROP TRIGGER fail_offer_commit ON {}.{}; '
                                 'DROP FUNCTION {}.fail_offer_commit()').format(schema, sql.Identifier(collection), schema))


def test_preparation_start_and_replay_work_without_legacy_execution(fleet):
    ws = fleet
    for _ in range(2):
        prepare_database(ws.settings.schema, ws.settings.password)
    with psycopg.connect(**ws.settings.connection_kwargs()) as conn:
        rights = conn.execute("""SELECT count(*),bool_or(has_function_privilege(current_user,p.oid,'EXECUTE'))
            FROM pg_proc p WHERE pronamespace=%s::regnamespace AND proname IN
            ('offer_operation','list_offers','save_promocode','promocode_card','assign_promocode',
             'list_promocodes','available_vehicle_tariffs')""", (ws.settings.schema,)).fetchone()
        assert rights == (0, None)
    engine = ws.client.app.state.offers.session_factory.kw['bind']
    statements = []
    def record(conn, cursor, statement, params, context, many):
        statements.append(statement)
    event.listen(engine, 'before_cursor_execute', record)
    try:
        tariff = ws.client.post('/admin/tariffs', headers=ws.headers,
            json={'name': 'Free ride', 'billing_mode': 'km', 'unit_rate': '10.00'}).json()
        service = ws.client.post('/admin/services', headers=ws.headers,
            json={'name': 'Free service', 'price': '0.00'}).json()
        promo = create(ws, percent='100.00')
        assert assign(ws, promo).status_code == 201
        assert ws.client.get(f'/vehicles/{ws.vehicles[0]}/tariffs', headers=ws.client_headers).status_code == 200
        assert ws.client.get('/services', headers=ws.client_headers).status_code == 200
        key = uuid4()
        changes = dict(tariff_id=tariff['id'], service_ids=[service['id']], promo_code=promo['code'])
        result = start(ws, key=key, **changes)
        assert result.status_code == 201, result.text
        assert result.json()['discount_pct'] == '100.00'
        assert start(ws, key=key, **changes).json() == result.json()
        assert assign(ws, promo).json() == {'code': 'PROMOCODE_ALREADY_ASSIGNED'}
        assert statements and not any('SELECT * FROM' in s for s in statements)
    finally:
        event.remove(engine, 'before_cursor_execute', record)


def test_upgrade_from_acl50_preserves_offers_assignments_and_history(deployment):
    name = 'offers_upgrade_' + uuid4().hex
    schema = sql.Identifier(name)
    settings = replace(deployment, schema=name)
    factory = make_session_factory(settings)
    try:
        with psycopg.connect(autocommit=True) as conn:
            with conn.transaction():
                conn.execute(sql.SQL('CREATE SCHEMA {} AUTHORIZATION {}; SET LOCAL ROLE {}; '
                                     'SET LOCAL search_path={}').format(
                    schema, sql.Identifier(OWNER), sql.Identifier(OWNER), schema))
                conn.execute('CREATE TABLE schema_migrations(version text PRIMARY KEY, '
                             'applied_at timestamptz NOT NULL DEFAULT current_timestamp)')
                for filename in MIGRATIONS:
                    if filename == "55_retire_legacy_functions.sql":
                        break
                    if filename == '51_offers_orm.sql':
                        break
                    conn.execute((ROOT / 'sql' / filename).read_text(encoding='utf-8'))
                    conn.execute('INSERT INTO schema_migrations(version) VALUES (%s)', (filename,))
                for version, _ in FUNCTION_UPDATES:
                    conn.execute('INSERT INTO schema_migrations(version) VALUES (%s)', (version,))
                conn.execute((ROOT / 'tests/control.sql').read_text(encoding='utf-8'))
                actor = conn.execute("""INSERT INTO users(full_name,birth_date,phone,email,
                    password_hash,role,verification_status) VALUES ('Upgrade admin','1990-01-01',
                    '+79000000011','upgradeadmin@example.test','$argon2id$unused','admin',NULL)
                    RETURNING id""").fetchone()[0]
                conn.execute((ROOT / 'sql/50_backend_roles.sql').read_text(encoding='utf-8'))
                conn.execute("INSERT INTO schema_migrations(version) VALUES ('50_backend_roles.sql')")
            with psycopg.connect(**settings.connection_kwargs()) as old_backend:
                promo = old_backend.execute(sql.SQL("SELECT card FROM {}.save_promocode(%s,NULL,"
                    "'UPGRADE',100,now()-interval '1 day',now()+interval '1 day',true)").format(schema),
                    (actor,)).fetchone()[0]
                old_backend.execute(sql.SQL('SELECT * FROM {}.assign_promocode(%s,2,%s)').format(schema),
                                    (actor, promo['id']))

            def snapshot():
                return {table: conn.execute(sql.SQL('SELECT jsonb_agg(to_jsonb(t) ORDER BY 1) FROM {}.{} t')
                    .format(schema, sql.Identifier(table))).fetchone()[0]
                    for table in ('tariffs', 'services', 'promocodes', 'user_promocodes', 'rentals',
                                  'rental_services', 'payments', 'audit_log')}

            before = snapshot()
            for _ in range(3):
                prepare_database(name, settings.password)
                assert snapshot() == before
            offers, promos = Offers(factory), Promocodes(factory)
            created = offers.save(actor, 'services', ServiceRequest(name='After upgrade', price='0.00'))
            assert created['price'] == 0
            assert promos.card(actor, promo['id'])['percent'] == 100
            with psycopg.connect(**settings.connection_kwargs()) as backend:
                assert backend.execute('SELECT to_regprocedure(%s)', (name + '.assign_promocode(bigint,bigint,bigint)',)).fetchone()[0] is None
    finally:
        factory.kw['bind'].dispose()
        with psycopg.connect(autocommit=True) as conn:
            conn.execute(sql.SQL('DROP SCHEMA IF EXISTS {} CASCADE').format(schema))
