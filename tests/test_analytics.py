from reports import report_sql
import pytest


def test_all_reports_execute(check):
    for number in range(1,10):
        check(report_sql(number)+";")


@pytest.mark.demo
def test_customer_without_trips(check):
    assert check(report_sql(3)+";") == "2|Второй"


@pytest.mark.demo
def test_revenue_by_month(check):
    assert check(report_sql(4)+";").splitlines() == ["2025-01-01|500.00","2025-02-01|600.00"]


@pytest.mark.demo
def test_dynamics_including_empty_month(check):
    assert check(report_sql(7)+";").splitlines() == [
        "2025-01-01|500.00||","2025-02-01|600.00|100.00|20.00","2025-03-01|0|-600.00|-100.00"]


@pytest.mark.demo
def test_materialized_refresh(check):
    assert check("REFRESH MATERIALIZED VIEW mv_monthly_revenue; SELECT sum(revenue) FROM mv_monthly_revenue;")=="1100.00"


def test_details_do_not_multiply_payments(check):
    assert check("""INSERT INTO services(name,price) VALUES ('A',0),('B',0);
        INSERT INTO rental_services VALUES (1,1,0),(1,2,0);
        INSERT INTO payments(rental_id,amount,status,attempted_at,request_key) VALUES (1,300,'failed',now(),gen_random_uuid());
        SELECT jsonb_array_length(services),paid,payment_attempts FROM v_rental_details WHERE id=1;""")=="2|300.00|2"
