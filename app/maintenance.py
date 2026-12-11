"""Administrative ORM reads and transactional maintenance operations."""
from app.maintenance_operations import run_open_maintenance, run_close_maintenance
from app import maintenance_queries
from app.transactions import run_operation


class Maintenance:
    def __init__(self, settings, session_factory):
        self.session_factory = session_factory
        self.settings = settings

    def list(self, actor_id, query):
        return run_operation(self.session_factory, actor_id, 'maintenance_reads', maintenance_queries.listing, query)

    def card(self, actor_id, maintenance_id):
        return run_operation(self.session_factory, actor_id, 'maintenance_reads', maintenance_queries.card, maintenance_id)

    def open(self, actor_id, body, key):
        result = run_open_maintenance(self.session_factory, actor_id, body.vehicle_id, body.reason, key)
        result['vehicle_id'] = result.pop('selected_vehicle_id')
        result['reason'] = result.pop('saved_reason')
        return result

    def close(self, actor_id, maintenance_id, body, key):
        result = run_close_maintenance(self.session_factory, actor_id, maintenance_id, body.end_km, body.end_fuel, key)
        result['maintenance_id'] = result.pop('closed_maintenance_id')
        return result
