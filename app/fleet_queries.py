"""Fleet read projections and snapshot-consistent pagination over ORM selects."""
from sqlalchemy import Text, cast, func, select, true
from sqlalchemy.dialects.postgresql import aggregate_order_by

from app.orm import Brand, Maintenance, Model, Rental, Tariff, Vehicle


def values(row):
    return {column.name: getattr(row, column.name) for column in row.__table__.columns}


def page(session, statement, query, *, reverse_tie=False):
    eligible = statement.cte('eligible')
    column = query.sort.lstrip('-')
    descending = query.sort.startswith('-')

    def order(relation):
        result = [relation.c[column].desc() if descending else relation.c[column].asc()]
        if column != 'id':
            result.append(relation.c.id.desc() if reverse_tie and descending else relation.c.id.asc())
        return result

    selected = select(eligible).order_by(*order(eligible)).limit(query.limit).offset(query.offset).cte('page')
    total = select(func.count().label('total')).select_from(eligible).cte('total')
    rows = session.execute(select(total.c.total, *selected.c).select_from(
        total.outerjoin(selected, true())).order_by(*order(selected))).mappings().all()
    return dict(items=[{key: value for key, value in row.items() if key != 'total'}
                       for row in rows if row['id'] is not None],
                total=rows[0]['total'], limit=query.limit, offset=query.offset)


def available_vehicles(session, query):
    # Decimal strings keep tariff precision through JSON decoding and API serialization.
    tariffs = select(func.jsonb_agg(aggregate_order_by(func.jsonb_build_object(
        'id', Tariff.id, 'name', Tariff.name, 'billing_mode', Tariff.billing_mode,
        'unit_rate', cast(Tariff.unit_rate, Text), 'currency', 'RUB'), Tariff.id)))\
        .where(Tariff.enabled).scalar_subquery()
    statement = select(Vehicle.id, Brand.name.label('brand'), Model.name.label('model'),
        Vehicle.license_plate_number, Vehicle.fuel_level, tariffs.label('tariffs'), Vehicle.model_id,
        Model.brand_id, Vehicle.fuel_type, Vehicle.kilometrage).join(Model, Model.id == Vehicle.model_id)\
        .join(Brand, Brand.id == Model.brand_id).where(
            Vehicle.status == 'available', Vehicle.fuel_level >= 15,
            select(Tariff.id).where(Tariff.enabled).exists(),
            ~select(Maintenance.id).where(Maintenance.vehicle_id == Vehicle.id,
                                         Maintenance.closed_at.is_(None)).exists(),
            ~select(Rental.id).where(Rental.vehicle_id == Vehicle.id, Rental.status == 'active').exists())
    for column, value in ((Model.brand_id, query.brand_id), (Vehicle.model_id, query.model_id),
                          (Vehicle.fuel_type, query.fuel_type)):
        if value is not None:
            statement = statement.where(column == value)
    return page(session, statement, query, reverse_tie=True)
