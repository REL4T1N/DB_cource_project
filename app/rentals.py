"""ORM catalog/history reads and committed rental/payment commands."""

from app.rental_start import run_start_rental
from app.rental_finish import run_finish_rental
from app.payments import run_retry_payment
from app.offer_operations import available_services, available_tariffs
from app.transactions import run_operation
from app import rental_queries


class Rentals:
    def __init__(self, settings, session_factory):
        self.session_factory = session_factory
        self.settings = settings

    def available(self, query):
        from app.fleet_queries import available_vehicles
        with self.session_factory.begin() as session:
            result = available_vehicles(session, query)
        return result

    def tariffs(self, actor_id, vehicle_id, query):
        return run_operation(self.session_factory, actor_id, 'offers', available_tariffs, vehicle_id, query)

    def services(self, query):
        with self.session_factory.begin() as session:
            result = available_services(session, query)
        return result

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
        with self.session_factory.begin() as session:
            result = rental_queries.history(session, user, query)
        return result

    def retry_payment(self, actor_id, rental_id, key):
        result = run_retry_payment(self.session_factory, actor_id, rental_id, key)
        result['rental_id'] = result.pop('paid_rental_id')
        return result

    def card(self, user, rental_id):
        with self.session_factory.begin() as session:
            result = rental_queries.card(session, user, rental_id)
        return result
