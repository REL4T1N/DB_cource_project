"""Fleet CRUD commits the vehicle, automatic maintenance and audit together."""
from app.database import call_function


class Vehicles:
    def __init__(self, settings):
        self.settings = settings

    def create(self, actor_id, body):
        return call_function(self.settings, 'create_vehicle', (
            actor_id, body.model_id, body.license_plate_number, body.vin, body.manufacture_year,
            body.fuel_type, body.fuel_level, body.kilometrage, body.commissioned_at))['card']

    def patch(self, actor_id, vehicle_id, body):
        return call_function(self.settings, 'patch_vehicle', (
            actor_id, vehicle_id, body.model_id, body.license_plate_number, body.vin,
            body.manufacture_year, body.fuel_type))['card']

    def delete(self, actor_id, vehicle_id):
        call_function(self.settings, 'delete_vehicle', (actor_id, vehicle_id))

    def card(self, actor_id, vehicle_id):
        return call_function(self.settings, 'get_vehicle_card', (actor_id, vehicle_id))['card']

    def page(self, actor_id, query):
        result = call_function(self.settings, 'list_vehicles', (
            actor_id, query.brand_id, query.model_id, query.status, query.fuel_type,
            query.limit, query.offset, query.sort))
        return {**result, 'limit': query.limit, 'offset': query.offset}
