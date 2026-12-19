from pathlib import Path
from decimal import Decimal, InvalidOperation
import json
import shutil
from types import SimpleNamespace
import os
import subprocess
import sys
import psycopg
from psycopg import sql
import pytest
from fastapi.testclient import TestClient
from app.main import create_app
from app.schemas import RegisterRequest
from scripts.create_admin import provision_admin
from scripts.manage_db import prepare_database
from scripts.db import run
from scripts.reports import report_sql
from test_administration import deployment as deployment,workspace as workspace,account_data,login_headers,operator
from test_rentals_api import db

PERIOD={'from':'2025-01-01T00:00:00+03:00','to':'2025-04-01T00:00:00+03:00'}
@pytest.fixture
def control(deployment):
    ws=SimpleNamespace(settings=deployment)
    db(ws,(Path(__file__).parent/'control.sql').read_text(encoding='utf-8'))
    admin=account_data();provision_admin(deployment,RegisterRequest.model_validate(admin),*operator())
    with TestClient(create_app(deployment)) as client:
        ws.client=client;ws.headers=login_headers(client,admin)
        yield ws

def report(ws,number,params=None):
    return ws.client.get('/reports/'+str(number),headers=ws.headers,params=params if params is not None else ({} if number in (1,3,9) else PERIOD))

@pytest.mark.parametrize('number',range(1,10))
def test_all_reports_access_and_conditional_parameters(workspace,number):
    ws=workspace
    params={} if number in (1,3,9) else PERIOD
    result=report(ws,number,params);assert result.status_code==200,result.text
    assert result.json()['report_id']==number
    assert ws.client.get('/reports/'+str(number),headers=ws.client_headers,params=params).status_code==403
    assert ws.client.get('/reports/'+str(number),params=params).status_code==401
    if number in (1,3,9): assert report(ws,number,PERIOD).status_code==422
    else: assert report(ws,number,{}).status_code==422
    assert report(ws,number,{**params,'extra':'x'}).status_code==422
    assert report(ws,number,{**params,'min_rentals':0}).status_code==(200 if number==2 else 422)

def test_independent_control_values_and_calendar(control):
    ws=control
    assert report(ws,3).json()['items']==[{'id':2,'full_name':db(ws,'SELECT full_name FROM users WHERE id=2')[0][0]}]
    assert report(ws,4).json()['items']==[{'month':'2025-01-01','revenue':'500.00'},{'month':'2025-02-01','revenue':'600.00'}]
    assert report(ws,7).json()['items']==[
        {'month':'2025-01-01','revenue':'500.00','change':None,'change_pct':None},
        {'month':'2025-02-01','revenue':'600.00','change':'100.00','change_pct':'20.00'},
        {'month':'2025-03-01','revenue':'0.00','change':'-600.00','change_pct':'-100.00'}]
    extended=report(ws,7,{**PERIOD,'to':'2025-05-01T00:00:00+03:00'}).json()['items']
    assert extended[-1]['change_pct'] is None
    assert report(ws,2).json()['items'][0]['trips']==3
    assert report(ws,2,{**PERIOD,'min_rentals':4}).json()['items']==[]
    utilization=report(ws,8).json()['items'][0]
    assert utilization=={'id':1,'observed_hours':'2160.00','occupied_hours':'1.83','utilization_pct':'0.08','position':1}
    db(ws,"INSERT INTO services(name,price) VALUES ('Unused',0)")
    assert report(ws,5).json()['items'][0]['orders']==0
    db(ws,"INSERT INTO vehicles(model_id,license_plate_number,vin,manufacture_year,fuel_type,fuel_level,kilometrage,status,commissioned_at) SELECT 1,'NEW'||i,lpad(i::text,17,'0'),2020,'petrol',50,0,'available','2024-01-01' FROM generate_series(2,5) i")
    ranked=report(ws,6).json()['items'];assert [r['id'] for r in ranked]==[1,2,3]
    assert [r['position'] for r in ranked]==[1,2,3]
    assert report(ws,1).json()['items'][0]['tariffs'][0]['unit_rate']=='10.00'


def test_moscow_half_open_windows_and_utilization_overlap(control):
    ws=control
    exact='2025-02-01T00:00:00+03:00'
    db(ws,"UPDATE payments SET attempted_at=%s WHERE rental_id=3",(exact,))
    assert report(ws,7,{'from':'2025-01-31T20:59:59Z','to':exact}).json()['items'][0]['revenue']=='0.00'
    assert report(ws,7,{'from':exact,'to':'2025-02-01T00:00:00.000001+03:00'}).json()['items'][0]['revenue']=='600.00'
    row=report(ws,8,{'from':'2025-01-05T10:15:00+03:00','to':'2025-01-05T10:45:00+03:00'}).json()['items'][0]
    assert row['observed_hours']=='0.50' and row['occupied_hours']=='0.25' and row['utilization_pct']=='50.00'


def test_repeat_acl_operator_refresh_and_sql_defense(control,monkeypatch):
    ws=control
    for _ in range(2): prepare_database(ws.settings.schema,ws.settings.password)
    assert report(ws,7).status_code==200
    env=dict(os.environ,DB_SCHEMA=ws.settings.schema)
    result=subprocess.run([sys.executable,'-m','scripts.manage_db','refresh-revenue'],env=env,capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert db(ws,'SELECT sum(revenue) FROM mv_monthly_revenue')[0][0]==1100
    with psycopg.connect(**ws.settings.connection_kwargs(),autocommit=True) as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege): conn.execute('REFRESH MATERIALIZED VIEW mv_monthly_revenue')
        signature=ws.settings.schema+'.report_analytics(bigint,integer,timestamptz,timestamptz,bigint)'
        assert conn.execute("SELECT has_function_privilege('public',%s,'EXECUTE')",(signature,)).fetchone()==(False,)
        conn.execute('CREATE TEMP TABLE users(id bigint,role text)');conn.execute("INSERT INTO pg_temp.users VALUES (2,'admin')")
        conn.execute('SET search_path=pg_temp,public')
        with pytest.raises(psycopg.errors.RaiseException,match='FORBIDDEN'):
            conn.execute(sql.SQL('SELECT * FROM {}.report_analytics(2,3,NULL,NULL,NULL)').format(sql.Identifier(ws.settings.schema)))

@pytest.mark.parametrize('params',[{'min_rentals':'-1'},{'min_rentals':'1.2'},{'min_rentals':'true'},{'from':'2025-01-01'},{'from':'2025-05-01T00:00:00Z'},{'to':'2024-12-31T00:00:00Z'}])
def test_invalid_report_parameters(workspace,params):
    assert report(workspace,2,{**PERIOD,**params}).status_code==422


def test_all_nine_cli_reports_match_control_api_without_historical_sql(control, tmp_path):
    root = Path(__file__).resolve().parents[1]
    (tmp_path / 'scripts').mkdir()
    for filename in ('db.py', 'reports.py'):
        shutil.copyfile(root / 'scripts' / filename, tmp_path / 'scripts' / filename)
    shutil.copytree(root / 'sql/analytics', tmp_path / 'sql/analytics')
    env = {k: v for k, v in os.environ.items() if not k.startswith('DB_') and k != 'JWT_SECRET'}
    env['PGOPTIONS'] = f'-c role=carsharing_owner -c search_path=pg_catalog,{control.settings.schema},pg_temp -c datestyle=ISO,DMY'
    env['PYTHONPATH'] = str(tmp_path)
    variables = dict(from_ts=PERIOD['from'], to_ts=PERIOD['to'], min_rentals=1)

    def normalized(value):
        if isinstance(value, dict):
            return {k: normalized(v) for k, v in value.items()}
        if isinstance(value, list):
            return [normalized(v) for v in value]
        if isinstance(value, str):
            try:
                return Decimal(value)
            except InvalidOperation:
                return value
        return value

    for number in range(1, 10):
        query = report_sql(number)
        # Отдельное соединение psql читает самостоятельный SQL. API вызывает
        # сохранённые функции baseline; контрольные значения независимо проверены выше.
        with pytest.MonkeyPatch.context() as options:
            options.setenv('PGOPTIONS', env['PGOPTIONS'])
            expected_text = run(query + ';', variables=variables).strip()
            expected = json.loads(run("SELECT coalesce(jsonb_agg(to_jsonb(result)),'[]'::jsonb) FROM (" +
                query + ') result;', variables=variables, tuples=True), parse_float=Decimal)
        response = report(control, number)
        assert response.status_code == 200, response.text
        assert normalized(response.json()['items']) == normalized(expected)
        for entrypoint in ('file', 'module'):
            command = [sys.executable] + ([str(tmp_path / 'scripts/reports.py')] if entrypoint == 'file'
                                         else ['-m', 'scripts.reports'])
            command += [str(number), '--from-ts', PERIOD['from'], '--to-ts', PERIOD['to'], '--min-rentals', '1']
            result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
            assert result.returncode == 0, result.stderr
            assert result.stdout.strip() == expected_text
