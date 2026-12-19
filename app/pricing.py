from decimal import Decimal, ROUND_HALF_UP, localcontext


def calculate_price(
    elapsed_seconds: Decimal, distance_km: int, billing_mode: str,
    unit_rate: Decimal, discount_pct: Decimal, services_total: Decimal,
) -> Decimal:
    numbers = {}
    for name, value in (
        ('elapsed_seconds', elapsed_seconds), ('unit_rate', unit_rate),
        ('discount_pct', discount_pct), ('services_total', services_total),
    ):
        if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
            raise ValueError(f'{name} must be a finite decimal')

        value = Decimal(value)
        if not value.is_finite() or value < 0:
            raise ValueError(f'{name} must be finite and nonnegative')

        numbers[name] = value

    elapsed_seconds, unit_rate, discount_pct, services_total = numbers.values()
    if unit_rate == 0:
        raise ValueError('unit_rate must be positive')
    if discount_pct > 100:
        raise ValueError('discount_pct must be between 0 and 100')
    if type(distance_km) is not int or not 0 <= distance_km <= 2147483647:
        raise ValueError('distance_km must be a nonnegative PostgreSQL integer')
    if billing_mode not in ('minute', 'km'):
        raise ValueError('billing_mode must be minute or km')

    # Увеличение точности Decimal.
    precision = 32 + len(str(distance_km)) + sum(
        len(v.as_tuple().digits) + abs(v.as_tuple().exponent) for v in numbers.values())
    with localcontext() as context:
        context.prec = precision
        if billing_mode == 'minute':
            minutes, seconds = divmod(elapsed_seconds, Decimal(60))
            units = max(Decimal(1), minutes + (1 if seconds else 0))
        else:
            units = Decimal(distance_km)
        total = units * unit_rate * (1 - discount_pct / 100) + services_total
        return total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
