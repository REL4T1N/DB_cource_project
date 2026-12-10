"""Deterministic historical simulation, independent of sessions and wall clocks."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import md5
from heapq import heappop, heappush
from random import Random
from uuid import UUID

from app.pricing import calculate_price
from app.vehicle_rules import automatic_maintenance_values, vehicle_status

GENERATOR_VERSION = 'python-events-v1'
MOSCOW = timezone(timedelta(hours=3))
START = datetime(2025, 1, 31, 9, tzinfo=MOSCOW)


def key(value):
    return UUID(md5(value.encode('utf-8'), usedforsecurity=False).hexdigest())


@dataclass
class Trip:
    start: dict
    km: int
    minutes: int
    services: list
    promo: dict | None
    finish: dict = field(default_factory=dict)
    payments: list = field(default_factory=list)
    job: dict | None = None


def simulate(cars, drivers, tariffs, services, promos, admin_id, count, seed, writer):
    rng = Random(seed)
    queue, active, cooldown = [], {}, {}
    started = completed = 0
    last_time = START
    for car in cars:
        if car['license_plate_number'] == 'DEMO1':
            fuel, due = 16, START
        elif car['license_plate_number'] == 'DEMO2':
            fuel, due = 17, START + timedelta(minutes=1)
        else:
            fuel, due = rng.randint(25, 95), START + timedelta(minutes=2 + rng.randrange(180))
        car['fuel_level'] = fuel
        heappush(queue, (due, car['id'], 'start', car, None))

    # Keep the requested completed count and at least one active operation on top.
    while completed < count or not active:
        instant, _, kind, car, trip = heappop(queue)
        last_time = instant
        if kind == 'start':
            started += 1
            candidate = rng.randrange(len(drivers))
            while True:
                driver = drivers[candidate]
                if driver not in active and instant >= cooldown.get(driver, START):
                    break
                candidate = (candidate + 1) % len(drivers)
            mode = 'km' if started in (1, 3) else 'minute' if started == 2 else rng.choice(('minute', 'km'))
            tariff = tariffs[mode]
            km, speed = (10, 30) if started in (1, 2) else (0, 30) if started == 3 else (
                rng.randint(3, 35), rng.randint(20, 45))
            minutes = max(1, (60 * km + speed - 1) // speed)
            selected = []
            if started in (1, 4) or (started > 4 and rng.random() < .10):
                selected.append(services['Детское кресло'])
            if started == 1 or (started > 4 and rng.random() < .04):
                selected.append(services['Бустер'])
            selected.sort(key=lambda s: s['id'])
            promo = promos['FIRST10' if started == 1 else 'FREE100'] if started in (1, 4) else None
            start = dict(user_id=driver, vehicle_id=car['id'], tariff_id=tariff['id'],
                start_time=instant, status='active', start_km=car['kilometrage'], start_fuel=car['fuel_level'],
                billing_mode=mode, unit_rate=tariff['unit_rate'],
                discount_pct=promo['percent'] if promo else Decimal(0), start_key=key(f'real-start-{started}'),
                start_payload=dict(vehicle_id=car['id'], tariff_id=tariff['id'],
                    service_ids=[s['id'] for s in selected], promo_code=promo['code'] if promo else None))
            trip = Trip(start, km, minutes, selected, promo)
            active[driver] = trip
            car['status'] = 'rented'
            due, next_kind = instant + timedelta(minutes=minutes), 'finish'
        elif kind == 'finish':
            remaining = trip.start['start_fuel'] - (max(1, (trip.km * 16 + 50) // 100) if trip.km else 0)
            end_km = trip.start['start_km'] + trip.km
            charge = calculate_price(Decimal(trip.minutes * 60), trip.km,
                trip.start['billing_mode'], trip.start['unit_rate'], trip.start['discount_pct'],
                sum((s['price'] for s in trip.services), Decimal(0)))
            finish_key = key('real-finish-' + str(trip.start['start_key']))
            trip.finish = dict(status='completed', end_time=instant, end_km=end_km, distance_km=trip.km,
                end_fuel=remaining, price=charge, finish_key=finish_key,
                finish_payload=dict(end_km=end_km, end_fuel=remaining))
            first = trip.start['start_key'] == key('real-start-1')
            failed = charge > 0 and (first or completed == count - 1)
            trip.payments.append(dict(amount=charge, status='failed' if failed else 'succeeded',
                                      attempted_at=instant, request_key=finish_key))
            driver = trip.start['user_id']
            if first:
                retry_at = instant + timedelta(minutes=1)
                trip.payments.append(dict(amount=charge, status='succeeded', attempted_at=retry_at,
                                          request_key=key('retry-' + str(trip.start['start_key']))))
                cooldown[driver] = retry_at
            elif failed:
                cooldown[driver] = datetime.max.replace(tzinfo=MOSCOW)
            del active[driver]
            car.update(kilometrage=end_km, fuel_level=remaining, status=vehicle_status(remaining))
            trip.job = automatic_maintenance_values(car['id'], remaining, instant)
            if trip.job:
                due, next_kind = instant + timedelta(minutes=rng.randint(20, 60)), 'refuel'
            else:
                due, next_kind = instant + timedelta(minutes=rng.randint(10, 90)), 'start'
            completed += 1
            writer.completed(trip)
        else:
            fuel = rng.randint(90, 100)
            trip.job.update(closed_by=admin_id, closed_at=instant,
                close_km=car['kilometrage'], close_fuel=fuel,
                close_key=key(f'real-close-{trip.start["start_key"]}'))
            writer.closed_job(trip.job)
            car.update(fuel_level=fuel, status='available')
            due, next_kind = instant + timedelta(minutes=rng.randint(10, 90)), 'start'
        heappush(queue, (due, car['id'], next_kind, car, trip if next_kind != 'start' else None))
    return dict(active=list(active.values()), cars=cars, last_time=last_time, started=started, completed=completed)
