import pytest
from test_administration import deployment as deployment, workspace as workspace
from test_rentals_api import fleet as fleet, db, start
from test_finish_api import finish, state

@pytest.mark.parametrize('collection,price', [('tariffs','unit_rate'),('services','price')])
def test_crud_filters_validation_and_roles(workspace,collection,price):
    ws=workspace
    body={'name':'Offer',price:'12.34'}
    if collection=='tariffs': body['billing_mode']='km'
    base='/admin/'+collection
    response=ws.client.post(base,headers=ws.headers,json=body)
    assert response.status_code==201,response.text
    card=response.json(); path=base+'/'+str(card['id'])
    assert card[price]=='12.34' and card['enabled'] is True
    assert ws.client.get(path,headers=ws.headers).json()==card
    assert ws.client.post(base,headers=ws.headers,json=body).status_code==409
    for value in (1,1.2,True,None,'NaN','Infinity','-1.00','1.001','1000000000000.00'):
        assert ws.client.patch(path,headers=ws.headers,json={price:value}).status_code==422
    for invalid in ({},{'id':1},{'enabled':None},{'name':''}):
        assert ws.client.patch(path,headers=ws.headers,json=invalid).status_code==422
    changed=ws.client.patch(path,headers=ws.headers,json={price:'0.01','enabled':False})
    assert changed.status_code==200,changed.text
    page=ws.client.get(base,headers=ws.headers,params={'name':'FFER','enabled':'false','sort':'-'+price,'limit':1,'offset':1}).json()
    assert page=={'items':[],'total':1,'limit':1,'offset':1}
    for query in ('?extra=1','?sort=bad','?limit=101','?enabled=yes'):
        assert ws.client.get(base+query,headers=ws.headers).status_code==422
    for method,route,data in [('get',base,None),('get',path,None),('post',base,body),('patch',path,{'enabled':True}),('delete',path,None)]:
        for headers,status in (({},401),(ws.client_headers,403)):
            assert ws.client.request(method,route,headers=headers,**({'json':data} if data else {})).status_code==status
    assert ws.client.delete(path,headers=ws.headers).status_code==204
    assert ws.client.get(path,headers=ws.headers).status_code==404

@pytest.mark.parametrize('mode', ['minute','km'])
def test_price_snapshots_disable_and_history(fleet,mode):
    ws=fleet
    tariff=ws.client.post('/admin/tariffs',headers=ws.headers,json={'name':'New','billing_mode':mode,'unit_rate':'10.00'}).json()
    service=ws.client.post('/admin/services',headers=ws.headers,json={'name':'New','price':'50.00'}).json()
    trip=start(ws,tariff_id=tariff['id'],service_ids=[service['id']]).json()
    assert ws.client.patch('/admin/tariffs/'+str(tariff['id']),headers=ws.headers,json={'unit_rate':'20.00'}).status_code==200
    assert ws.client.patch('/admin/services/'+str(service['id']),headers=ws.headers,json={'price':'70.00'}).status_code==200
    receipt=finish(ws,trip['rental_id'],end_km=100).json()
    assert receipt['price']==('60.00' if mode=='minute' else '50.00'),receipt
    next_trip=start(ws,tariff_id=tariff['id'],service_ids=[service['id']]).json()
    receipt=finish(ws,next_trip['rental_id'],end_km=100).json()
    assert receipt['price']==('90.00' if mode=='minute' else '70.00'),receipt
    for collection,entry in [('tariffs',tariff),('services',service)]:
        assert ws.client.delete('/admin/'+collection+'/'+str(entry['id']),headers=ws.headers).json()['code']=='RESOURCE_IN_USE'
        assert ws.client.patch('/admin/'+collection+'/'+str(entry['id']),headers=ws.headers,json={'enabled':False}).status_code==200
    before=state(ws)
    assert start(ws,tariff_id=tariff['id']).status_code==409
    assert start(ws,service_ids=[service['id']]).status_code==422
    assert state(ws)==before
    for row in ws.client.get('/admin/tariffs',headers=ws.headers).json()['items']:
        ws.client.patch('/admin/tariffs/'+str(row['id']),headers=ws.headers,json={'enabled':False})
    assert ws.client.get('/vehicles/available',headers=ws.client_headers).json()['total']==0


def test_exact_money_pages_repeat_acl_and_sql_security(workspace):
    import psycopg
    from psycopg import sql
    from scripts.manage_db import prepare_database
    ws=workspace
    for name,price in [('B','999999999999.99'),('A','0.00'),('C','0.01')]:
        r=ws.client.post('/admin/services',headers=ws.headers,json={'name':name,'price':price})
        assert r.status_code==201 and r.json()['price']==price
    assert [r['name'] for r in ws.client.get('/admin/services?sort=price',headers=ws.headers).json()['items']]==['A','C','B']
    page=ws.client.get('/admin/services?sort=name&limit=1&offset=1',headers=ws.headers).json()
    assert page['items'][0]['name']=='B' and page['total']==3
    for _ in range(2): prepare_database(ws.settings.schema,ws.settings.password)
    assert ws.client.get('/admin/services',headers=ws.headers).json()['total']==3
    with psycopg.connect(**ws.settings.connection_kwargs(),autocommit=True) as conn:
        for statement in ('UPDATE users SET role=\'admin\'','DELETE FROM rentals'):
            with pytest.raises(psycopg.errors.InsufficientPrivilege): conn.execute(statement)
        conn.execute('CREATE TEMP TABLE users(id bigint,role text)')
        conn.execute("INSERT INTO pg_temp.users VALUES (%s,'admin')",(ws.regular_id,))
        conn.execute('SET search_path=pg_temp,public')
        with pytest.raises(psycopg.errors.UndefinedFunction):
            conn.execute(sql.SQL("SELECT * FROM {}.offer_operation(%s,'services','delete',1,NULL)").format(sql.Identifier(ws.settings.schema)),(ws.regular_id,))


def test_offer_technical_failure_is_atomic(workspace):
    ws=workspace
    offer=ws.client.post('/admin/services',headers=ws.headers,json={'name':'Offer','price':'50.00'}).json()
    db(ws,"""CREATE FUNCTION fail_offer() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='private failure'; END $$;
        CREATE TRIGGER fail_offer AFTER UPDATE ON services FOR EACH ROW EXECUTE FUNCTION fail_offer();""")
    response=ws.client.patch('/admin/services/'+str(offer['id']),headers=ws.headers,json={'price':'100.00','enabled':False})
    assert response.status_code==500 and response.json()=={'code':'INTERNAL_ERROR'}
    assert ws.client.get('/admin/services/'+str(offer['id']),headers=ws.headers).json()==offer
