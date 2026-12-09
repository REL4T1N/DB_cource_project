"""Maintenance uses checked read functions and the existing transactional SQL operations."""
from app.maintenance_operations import run_open_maintenance, run_close_maintenance
from app.database import call_function


class Maintenance:
    def __init__(self, settings, session_factory):
        self.session_factory = session_factory
        self.settings = settings

    def list(self, actor_id, query):
        result = call_function(self.settings, 'list_maintenance', (
            actor_id, query.state, query.vehicle_id, query.origin, query.limit, query.offset, query.sort))
        return {**result, 'limit': query.limit, 'offset': query.offset}

    def card(self, actor_id, maintenance_id):
        return call_function(self.settings, 'get_maintenance_card', (actor_id, maintenance_id))['card']

    def open(self, actor_id, body, key):
        result = run_open_maintenance(self.session_factory, actor_id, body.vehicle_id, body.reason, key)
        result['vehicle_id'] = result.pop('selected_vehicle_id')
        result['reason'] = result.pop('saved_reason')
        return result

    def close(self, actor_id, maintenance_id, body, key):
        result = run_close_maintenance(self.session_factory, actor_id, maintenance_id, body.end_km, body.end_fuel, key)
        result['maintenance_id'] = result.pop('closed_maintenance_id')
        return result
