"""Parameterized catalog reads and owner-scoped rental reads under the API LOGIN."""
from decimal import Decimal
from functools import partial
import json

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import set_json_loads

from app.rental_start import run_start_rental
from app.rental_finish import run_finish_rental
from app.payments import run_retry_payment
from app.database import call_function
from app.errors import ApiError


class Rentals:
    def __init__(self, settings, session_factory):
        self.session_factory = session_factory
        self.settings = settings

    def _read(self, statement, parameters):
        with psycopg.connect(**self.settings.connection_kwargs(), row_factory=dict_row) as conn:
            set_json_loads(partial(json.loads, parse_float=Decimal), conn)
            return conn.execute(statement, parameters).fetchone()

    def _page(self, view, query, filters):
        # Every identifier originates in a route-specific allowlist, never raw request text.
        descending = query.sort.startswith('-')
        field = query.sort.lstrip('-')
        direction = sql.SQL('DESC' if descending else 'ASC')
        order = sql.SQL('{} {}').format(sql.Identifier(field), direction)
        if field != 'id':
            order += sql.SQL(', id {}').format(direction)
        clauses = [sql.SQL(clause) for clause, value in filters]
        where = sql.SQL(' AND ').join(clauses) if clauses else sql.SQL('true')
        statement = sql.SQL('''WITH eligible AS MATERIALIZED (
            SELECT * FROM {}.{} WHERE {}
        ), page AS (
            SELECT *, row_number() OVER (ORDER BY {}) AS position FROM eligible
            ORDER BY {} LIMIT %s OFFSET %s
        ) SELECT coalesce(jsonb_agg(to_jsonb(p)-'position' ORDER BY position),'[]'::jsonb) AS items,
            (SELECT count(*) FROM eligible) AS total FROM page p''').format(
                sql.Identifier(self.settings.schema), sql.Identifier(view), where, order, order)
        result = self._read(statement, [value for clause, value in filters] + [query.limit, query.offset])
        return {**result, 'limit': query.limit, 'offset': query.offset}

    def available(self, query):
        filters = [(name + '=%s', getattr(query, name))
                   for name in ('brand_id', 'model_id', 'fuel_type') if getattr(query, name) is not None]
        return self._page('v_available_vehicle_catalog', query, filters)

    def tariffs(self, actor_id, vehicle_id, query):
        items = call_function(self.settings, 'available_vehicle_tariffs', (actor_id, vehicle_id))['items']
        if query.sort == '-id':
            items.reverse()
        return {'items': items[query.offset:query.offset + query.limit], 'total': len(items),
                'limit': query.limit, 'offset': query.offset}

    def services(self, query):
        filters = [('enabled=%s', True)]
        if query.enabled is not None:
            filters.append(('enabled=%s', query.enabled))
        if query.name is not None:
            filters.append(('strpos(lower(name),lower(%s))>0', query.name))
        return self._page('services', query, filters)

    def start(self, actor_id, body, key):
        result = run_start_rental(self.session_factory, actor_id, body.vehicle_id, body.tariff_id, body.service_ids, body.promo_code, key)
        result['vehicle_id'] = result.pop('selected_vehicle_id')
        result['tariff_id'] = result.pop('selected_tariff_id')
        return result

    def finish(self, actor_id, rental_id, body, key):
        result = run_finish_rental(self.session_factory, actor_id, rental_id, body.end_km, body.end_fuel, key)
        result['rental_id'] = result.pop('finished_rental_id')
        result['end_km'] = result.pop('final_km')
        result['end_fuel'] = result.pop('final_fuel')
        return result

    def history(self, user, query):
        filters = []
        if user['role'] != 'admin':
            filters.append(('user_id=%s', user['id']))
        for name in ('status', 'vehicle_id', 'user_id'):
            if getattr(query, name) is not None:
                filters.append((name + '=%s', getattr(query, name)))
        if query.from_time is not None:
            filters.append(('start_time>=%s', query.from_time))
        if query.to_time is not None:
            filters.append(('start_time<%s', query.to_time))
        return self._page('v_rental_cards', query, filters)

    def retry_payment(self, actor_id, rental_id, key):
        result = run_retry_payment(self.session_factory, actor_id, rental_id, key)
        result['rental_id'] = result.pop('paid_rental_id')
        return result

    def card(self, user, rental_id):
        statement = sql.SQL('SELECT * FROM {}.v_rental_cards WHERE id=%s').format(
            sql.Identifier(self.settings.schema))
        parameters = [rental_id]
        if user['role'] != 'admin':
            statement += sql.SQL(' AND user_id=%s')
            parameters.append(user['id'])
        result = self._read(statement, parameters)
        if result is None:
            raise ApiError(404, 'NOT_FOUND', field='rental_id')
        return result
