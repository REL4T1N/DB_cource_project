from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
from uuid import uuid4
import pytest
from test_administration import deployment,workspace,account_data,login_headers
from test_rentals_api import fleet,db,start
from test_finish_api import finish,state

def data(**changes):
    now=datetime.now(timezone.utc)
    return {'code':' welcome ','percent':'50.00','valid_from':(now-timedelta(days=1)).isoformat(),'valid_until':(now+timedelta(days=1)).isoformat(),**changes}
def create(ws,**changes):
    r=ws.client.post('/admin/promocodes',headers=ws.headers,json=data(**changes)); assert r.status_code==201,r.text
    return r.json()
def assign(ws,promo,user=None):
    return ws.client.post(f'/admin/users/{user or ws.regular_id}/promocodes',headers=ws.headers,json={'promocode_id':promo['id']})

@pytest.mark.parametrize('percent,expected',[('50.00','99.95'),('100.00','50.00')])
def test_discount_snapshot_services_replay_and_assignment(fleet,percent,expected):
    ws=fleet; promo=create(ws,percent=percent)
    assert promo['code']=='WELCOME'
    assert assign(ws,promo).status_code==201
    assert ws.client.get('/me/promocodes',headers=ws.client_headers).json()['items'][0]['used_at'] is None
    key=uuid4(); result=start(ws,key=key,tariff_id=ws.tariffs[1],service_ids=[ws.services[1]],promo_code=' welcome ')
    assert result.status_code==201,result.text
    trip=result.json()
    assert start(ws,key=key,tariff_id=ws.tariffs[1],service_ids=[ws.services[1]],promo_code='WELCOME').json()==trip
    assert ws.client.patch('/admin/promocodes/'+str(promo['id']),headers=ws.headers,json={'percent':'1.00'}).status_code==200
    receipt=finish(ws,trip['rental_id']).json(); assert receipt['price']==expected,receipt
    before=state(ws)
    assert start(ws,promo_code='WELCOME').json()['code']=='INVALID_PROMOCODE'
    assert assign(ws,promo).json()['code']=='PROMOCODE_ALREADY_ASSIGNED'
    assert state(ws)==before
    item=ws.client.get('/me/promocodes',headers=ws.client_headers).json()['items'][0]
    assert item['rental_id']==trip['rental_id'] and item['used_at'] is not None
    assert ws.client.delete('/admin/promocodes/'+str(promo['id']),headers=ws.headers).json()['code']=='RESOURCE_IN_USE'

def test_crud_filters_validation_and_roles(workspace):
    ws=workspace; promo=create(ws); path='/admin/promocodes/'+str(promo['id'])
    assert ws.client.get(path,headers=ws.headers).json()==promo
    assert ws.client.post('/admin/promocodes',headers=ws.headers,json=data(code='WELCOME')).status_code==409
    for body in ({},{'percent':0},{'percent':'0.00'},{'percent':'100.01'},{'percent':'1.001'},{'code':''},{'enabled':None},{'id':1},{'valid_from':'2026-01-01'}):
        assert ws.client.patch(path,headers=ws.headers,json=body).status_code==422
    assert ws.client.patch(path,headers=ws.headers,json={'valid_until':promo['valid_from']}).status_code==422
    assert ws.client.patch(path,headers=ws.headers,json={'enabled':False}).status_code==200
    page=ws.client.get('/admin/promocodes?code=welcome&enabled=false&sort=-valid_until&limit=1&offset=1',headers=ws.headers).json()
    assert page=={'items':[],'limit':1,'offset':1,'total':1}
    for query in ('?name=x','?sort=percent','?enabled=yes','?limit=101','?offset=-1'):
        assert ws.client.get('/admin/promocodes'+query,headers=ws.headers).status_code==422
    for method,route,body in [('get','/admin/promocodes',None),('get',path,None),('post','/admin/promocodes',data(code='X')),('patch',path,{'enabled':True}),('delete',path,None),('post',f'/admin/users/{ws.regular_id}/promocodes',{'promocode_id':promo['id']})]:
        for headers,status in (({},401),(ws.client_headers,403)):
            assert ws.client.request(method,route,headers=headers,**({'json':body} if body else {})).status_code==status
    assert ws.client.get('/me/promocodes',headers=ws.headers).status_code==403
    assert ws.client.get('/me/promocodes').status_code==401
    assert ws.client.delete(path,headers=ws.headers).status_code==204
    assert ws.client.get(path,headers=ws.headers).status_code==404

def test_recipient_owner_scope_and_concurrent_assignment(workspace):
    ws=workspace; promo=create(ws)
    assert assign(ws,promo,user=ws.admin_id).json()['code']=='INVALID_RECIPIENT'
    assert assign(ws,promo,user=2**63-1).status_code==404
    with ThreadPoolExecutor(max_workers=2) as pool: results=list(pool.map(lambda _:assign(ws,promo),range(2)))
    assert sorted(r.status_code for r in results)==[201,409]
    other=account_data();ws.client.post('/auth/register',json=other)
    headers=login_headers(ws.client,other)
    assert ws.client.get('/me/promocodes',headers=headers).json()['total']==0
    assert ws.client.get('/me/promocodes?user_id='+str(ws.regular_id),headers=headers).status_code==422

@pytest.mark.parametrize('kind',['expired','foreign','disabled'])
def test_inapplicable_codes_leave_no_partial_start(fleet,kind):
    ws=fleet; changes={}
    if kind=='expired': changes={'valid_from':'2020-01-01T00:00:00Z','valid_until':'2021-01-01T00:00:00Z'}
    if kind=='disabled': changes={'enabled':False}
    promo=create(ws,**changes)
    if kind!='foreign': assert assign(ws,promo).status_code==201
    before=state(ws)
    assert start(ws,promo_code=promo['code']).json()['code']=='INVALID_PROMOCODE'
    assert state(ws)==before
    assert db(ws,'SELECT count(*) FROM user_promocodes WHERE used_at IS NOT NULL')==[(0,)]


def test_repeat_acl_and_safe_sql(workspace):
    import psycopg
    from psycopg import sql
    from scripts.manage_db import prepare_database
    ws=workspace; promo=create(ws); assert assign(ws,promo).status_code==201
    for _ in range(2): prepare_database(ws.settings.schema,ws.settings.password)
    assert ws.client.get('/me/promocodes',headers=ws.client_headers).json()['total']==1
    with psycopg.connect(**ws.settings.connection_kwargs(),autocommit=True) as conn:
        for statement in ('DELETE FROM promocodes','UPDATE user_promocodes SET assigned_at=now()'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege): conn.execute(statement)
        names=['save_promocode','promocode_card','assign_promocode','list_promocodes']
        rows=conn.execute("SELECT has_function_privilege('public',p.oid,'EXECUTE'),prosecdef,proconfig FROM pg_proc p WHERE pronamespace=%s::regnamespace AND proname=ANY(%s)",(ws.settings.schema,names)).fetchall()
        assert len(rows)==4 and all(not public and definer and 'pg_temp' in config[0] for public,definer,config in rows)
        conn.execute('CREATE TEMP TABLE users(id bigint,role text)')
        conn.execute("INSERT INTO pg_temp.users VALUES (%s,'admin')",(ws.regular_id,))
        conn.execute('SET search_path=pg_temp,public')
        with pytest.raises(psycopg.errors.RaiseException,match='FORBIDDEN'):
            conn.execute(sql.SQL('SELECT * FROM {}.assign_promocode(%s,%s,%s)').format(sql.Identifier(ws.settings.schema)),(ws.regular_id,ws.regular_id,promo['id']))

@pytest.mark.parametrize('sqlstate,failures,status',[('40001',1,201),('40P01',2,201),('40001',3,503),('XX000',1,500)])
def test_assignment_failure_rolls_back_and_retries(workspace,sqlstate,failures,status):
    from psycopg import sql
    ws=workspace; promo=create(ws)
    db(ws,'CREATE SEQUENCE promo_attempts')
    db(ws,sql.SQL("""CREATE FUNCTION fail_assignment() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
        BEGIN IF nextval({sequence})<={failures} THEN RAISE EXCEPTION USING ERRCODE={state},MESSAGE='private failure'; END IF; RETURN NEW; END $$;
        CREATE TRIGGER fail_assignment AFTER INSERT ON user_promocodes FOR EACH ROW EXECUTE FUNCTION fail_assignment();""").format(sequence=sql.Literal(ws.settings.schema+'.promo_attempts'),failures=sql.Literal(failures),state=sql.Literal(sqlstate)))
    response=assign(ws,promo);assert response.status_code==status,response.text
    assert db(ws,'SELECT count(*) FROM user_promocodes')==[(1 if status==201 else 0,)]
    if status!=201:
        assert response.json()['code']==('TEMPORARILY_UNAVAILABLE' if status==503 else 'INTERNAL_ERROR')
        db(ws,'DROP TRIGGER fail_assignment ON user_promocodes')
        assert assign(ws,promo).status_code==201


def test_exact_valid_until_boundary_with_frozen_database_clock(fleet):
    from psycopg import sql
    import psycopg
    ws=fleet
    cutoff=db(ws,'SELECT clock_timestamp()')[0][0]
    promo=create(ws,valid_from=(cutoff-timedelta(days=1)).isoformat(),valid_until=cutoff.isoformat())
    assert assign(ws,promo).status_code==201
    db(ws,"UPDATE user_promocodes SET assigned_at=%s",(cutoff-timedelta(minutes=1),))
    # Freeze only the clock read in the isolated test schema; retain the production comparison.
    with psycopg.connect() as conn:
        definition=conn.execute("SELECT pg_get_functiondef(p.oid) FROM pg_proc p WHERE pronamespace=%s::regnamespace AND proname='start_rental'",(ws.settings.schema,)).fetchone()[0]
        needle='started := clock_timestamp();'
        assert needle in definition
        conn.execute(definition.replace(needle,"started := '"+cutoff.isoformat()+"'::timestamptz;"))
    before=state(ws)
    assert start(ws,promo_code=promo['code']).json()['code']=='INVALID_PROMOCODE'
    assert state(ws)==before
    assert ws.client.patch('/admin/promocodes/'+str(promo['id']),headers=ws.headers,json={'valid_until':(cutoff+timedelta(microseconds=1)).isoformat()}).status_code==200
    assert start(ws,promo_code=promo['code']).status_code==201
