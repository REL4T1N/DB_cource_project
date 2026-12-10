"""Bounded historical writes; SQL triggers retain INSERT/UPDATE audit events."""
from datetime import timedelta

from sqlalchemy import BigInteger, column, insert, update, values

from app.orm import Maintenance, Payment, Rental, RentalService, UserPromocode


def insert_rows(session, model, rows, *returning):
    if not rows:
        return []
    result = session.execute(insert(model).returning(*(returning or (next(iter(model.__table__.primary_key)),)))
        .execution_options(render_nulls=True), rows)
    return result.all()


def update_rows(session, model, rows, fields):
    if not rows:
        return
    source = values(column('pk', BigInteger), *(column(f, model.__table__.c[f].type) for f in fields),
                    name='fixture_updates').data([(row['id'], *(row[f] for f in fields)) for row in rows])
    session.execute(update(model.__table__).where(model.id == source.c.pk)
                    .values({f: source.c[f] for f in fields}))


FINISH_FIELDS = ('status', 'end_time', 'end_km', 'distance_km', 'end_fuel', 'price', 'finish_key', 'finish_payload')
CLOSE_FIELDS = ('closed_by', 'closed_at', 'close_km', 'close_fuel', 'close_key')
JOB_FIELDS = ('vehicle_id', 'source_rental_id', 'origin', 'reason', 'opened_at', 'opened_by',
              'closed_by', 'closed_at', 'open_key', 'close_key', 'close_km', 'close_fuel')


class HistoryWriter:
    def __init__(self, session, batch_size):
        self.session, self.batch_size = session, batch_size
        self.pending, self.closes = [], []
        self.counts = dict(rentals=0, payments=0, maintenance=0, rental_services=0, user_promocodes=0, batches=0)

    def completed(self, trip):
        self.pending.append(trip)
        if len(self.pending) >= self.batch_size:
            self.flush()

    def closed_job(self, job):
        if '_id' in job:
            self.closes.append(dict(id=job['_id'], **{f: job[f] for f in CLOSE_FIELDS}))

    def flush(self):
        # Release prior open jobs before inserting the next service for that car.
        update_rows(self.session, Maintenance, self.closes, CLOSE_FIELDS)
        self.closes.clear()
        if not self.pending:
            return
        # Each wave has distinct clients/cars. Insert active, then complete before
        # the next wave, retaining partial unique indexes and both audit snapshots.
        waves, car_round, user_round = [], {}, {}
        for trip in self.pending:
            car, user = trip.start['vehicle_id'], trip.start['user_id']
            index = max(car_round.get(car, 0), user_round.get(user, 0))
            while len(waves) <= index:
                waves.append([])
            waves[index].append(trip)
            car_round[car] = user_round[user] = index + 1
        ids = {}
        for wave in waves:
            ids.update({request: pk for pk, request in insert_rows(self.session, Rental,
                [trip.start for trip in wave], Rental.id, Rental.start_key)})
            update_rows(self.session, Rental,
                [dict(id=ids[trip.start['start_key']], **trip.finish) for trip in wave], FINISH_FIELDS)
        self.related(self.pending, ids)
        self.counts['rentals'] += len(self.pending)
        self.counts['batches'] += 1
        self.pending.clear()

    def related(self, trips, ids):
        services, payments, assignments, jobs = [], [], [], []
        job_objects = {}
        for trip in trips:
            pk = ids[trip.start['start_key']]
            services.extend(dict(rental_id=pk, service_id=s['id'], unit_price=s['price']) for s in trip.services)
            payments.extend(dict(rental_id=pk, **p) for p in trip.payments)
            if trip.promo:
                assignments.append(dict(user_id=trip.start['user_id'], promocode_id=trip.promo['id'],
                    assigned_at=trip.start['start_time'] - timedelta(days=1),
                    used_at=trip.start['start_time'], rental_id=pk))
            if trip.job:
                row = {f: trip.job.get(f) for f in JOB_FIELDS}
                row['source_rental_id'] = pk
                jobs.append(row)
                job_objects[pk] = trip.job
        insert_rows(self.session, RentalService, services)
        insert_rows(self.session, Payment, payments)
        insert_rows(self.session, UserPromocode, assignments)
        for pk, source in insert_rows(self.session, Maintenance, jobs, Maintenance.id, Maintenance.source_rental_id):
            job_objects[source]['_id'] = pk
        for name, rows in (('rental_services', services), ('payments', payments),
                           ('user_promocodes', assignments), ('maintenance', jobs)):
            self.counts[name] += len(rows)

    def active(self, trips):
        self.flush()
        ids = {request: pk for pk, request in insert_rows(self.session, Rental,
            [trip.start for trip in trips], Rental.id, Rental.start_key)}
        self.related(trips, ids)
        self.counts['rentals'] += len(trips)
