from hashlib import sha256
import json

from psycopg import sql


def catalog(conn, schema):
    queries = {
        'domains': """SELECT t.typname,format_type(t.typbasetype,t.typtypmod),t.typnotnull,
            t.typdefault,t.typacl::text,r.rolname FROM pg_type t JOIN pg_roles r ON r.oid=t.typowner
            WHERE t.typnamespace=%s::regnamespace AND t.typtype='d' ORDER BY 1""",
        'roles': """SELECT rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,
            rolbypassrls,rolinherit FROM pg_roles WHERE rolname IN
            ('carsharing_owner','carsharing_api','carsharing_backend') ORDER BY 1""",
        'memberships': """SELECT parent.rolname,child.rolname,m.admin_option
            FROM pg_auth_members m JOIN pg_roles parent ON parent.oid=m.roleid
            JOIN pg_roles child ON child.oid=m.member WHERE child.rolname IN
            ('carsharing_owner','carsharing_api','carsharing_backend') ORDER BY 1,2""",
        'relations': """SELECT c.relname,c.relkind,r.rolname,c.relrowsecurity,c.relforcerowsecurity
            FROM pg_class c JOIN pg_roles r ON r.oid=c.relowner
            WHERE c.relnamespace=%s::regnamespace AND c.relkind IN ('r','v','m','S') ORDER BY 1""",
        'columns': """SELECT c.relname,a.attnum,a.attname,format_type(a.atttypid,a.atttypmod),
            a.attnotnull,a.attidentity,a.attgenerated,pg_get_expr(d.adbin,d.adrelid)
            FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
            LEFT JOIN pg_attrdef d ON d.adrelid=c.oid AND d.adnum=a.attnum
            WHERE c.relnamespace=%s::regnamespace AND a.attnum>0 AND NOT a.attisdropped
            AND c.relkind IN ('r','v','m') ORDER BY 1,2""",
        'constraints': """SELECT coalesce(c.relname,t.typname),x.conname,x.contype,
            pg_get_constraintdef(x.oid),x.convalidated,x.condeferrable,x.condeferred
            FROM pg_constraint x LEFT JOIN pg_class c ON c.oid=x.conrelid
            LEFT JOIN pg_type t ON t.oid=x.contypid WHERE x.connamespace=%s::regnamespace ORDER BY 1,2""",
        'indexes': """SELECT c.relname,pg_get_indexdef(c.oid) FROM pg_class c
            WHERE c.relnamespace=%s::regnamespace AND c.relkind='i' ORDER BY 1""",
        'views': """SELECT c.relname,pg_get_viewdef(c.oid) FROM pg_class c
            WHERE c.relnamespace=%s::regnamespace AND c.relkind IN ('v','m') ORDER BY 1""",
        'functions': """SELECT p.proname,pg_get_function_identity_arguments(p.oid),
            pg_get_functiondef(p.oid),r.rolname FROM pg_proc p JOIN pg_roles r ON r.oid=p.proowner
            WHERE p.pronamespace=%s::regnamespace ORDER BY 1,2""",
        'triggers': """SELECT c.relname,t.tgname,pg_get_triggerdef(t.oid),t.tgenabled
            FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
            WHERE c.relnamespace=%s::regnamespace AND NOT t.tgisinternal ORDER BY 1,2""",
        'sequences': """SELECT c.relname,format_type(s.seqtypid,NULL),s.seqstart,s.seqincrement,
            s.seqmax,s.seqmin,s.seqcache,s.seqcycle FROM pg_sequence s JOIN pg_class c ON c.oid=s.seqrelid
            WHERE c.relnamespace=%s::regnamespace ORDER BY 1""",
        'table_acl': """SELECT c.relname,c.relacl::text FROM pg_class c
            WHERE c.relnamespace=%s::regnamespace ORDER BY 1""",
        'column_acl': """SELECT c.relname,a.attname,a.attacl::text FROM pg_attribute a
            JOIN pg_class c ON c.oid=a.attrelid WHERE c.relnamespace=%s::regnamespace
            AND a.attnum>0 AND a.attacl IS NOT NULL ORDER BY 1,2""",
        'function_acl': """SELECT proname,pg_get_function_identity_arguments(oid),proacl::text
            FROM pg_proc WHERE pronamespace=%s::regnamespace ORDER BY 1,2""",
        'default_acl': """SELECT r.rolname,d.defaclobjtype,d.defaclacl::text FROM pg_default_acl d
            JOIN pg_roles r ON r.oid=d.defaclrole WHERE d.defaclnamespace=%s::regnamespace
            OR (d.defaclnamespace=0 AND r.rolname='carsharing_owner') ORDER BY 1,2,3""",
        'schema_acl': """SELECT r.rolname,n.nspacl::text FROM pg_namespace n
            JOIN pg_roles r ON r.oid=n.nspowner WHERE n.oid=%s::regnamespace""",
        'settings': 'SELECT * FROM "' + schema + '".payment_simulator_config ORDER BY 1',
    }
    result = {}
    with conn.transaction():
        conn.execute("SELECT set_config('search_path', %s, true)", (schema,))
        for key, query in queries.items():
            rows = conn.execute(query, (schema,) if '%s' in query else ()).fetchall()
            result[key] = json.loads(json.dumps(rows, default=str).replace(schema, '<schema>'))
    return result


def snapshot(conn, schema, *, deployment=True):
    """Полные значения, состояния последовательностей, объекты, ACL и конфигурация развёртывания кластера."""
    result = {'catalog': catalog(conn, schema)}
    for name, kind in conn.execute("""SELECT relname,relkind FROM pg_class
            WHERE relnamespace=%s::regnamespace AND relkind IN ('r','m','S') ORDER BY 1""", (schema,)):
        relation = sql.Identifier(schema, name)
        if kind == 'S':
            result[name] = conn.execute(sql.SQL('SELECT last_value,is_called FROM {}').format(relation)).fetchall()
        else:
            result[name] = conn.execute(sql.SQL('SELECT to_jsonb(t) FROM {} t ORDER BY to_jsonb(t)::text')
                                        .format(relation)).fetchall()
    if not deployment:
        return result
    # Хешируем состояние ролей с секретами, чтобы сбой не вывел даже хеши паролей.
    roles = conn.execute("""SELECT to_jsonb(r)::text FROM pg_authid r WHERE rolname IN
        ('carsharing_owner','carsharing_api','carsharing_backend') ORDER BY rolname""").fetchall()
    result['credentials'] = sha256(repr(roles).encode()).hexdigest()
    result['role_settings'] = conn.execute('SELECT * FROM pg_db_role_setting ORDER BY setdatabase,setrole').fetchall()
    result['database_acl'] = conn.execute('SELECT datacl::text FROM pg_database WHERE datname=current_database()').fetchall()
    return result
