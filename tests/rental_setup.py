"""Shared data for Python rental contracts (no legacy commands)."""
SETUP = """
UPDATE users SET verification_status='verified' WHERE id=2;
INSERT INTO driving_licenses(user_id,driving_license_id,issue_date,expiration_date)
VALUES(2,'TEST-LICENSE',(clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date-1,
       (clock_timestamp() AT TIME ZONE 'Europe/Moscow')::date+1);
INSERT INTO license_categories VALUES(1,'B');
INSERT INTO services(name,price) VALUES('Seat',80),('Insurance',20);
INSERT INTO promocodes(code,percent,valid_from,valid_until)
VALUES('SALE',10,clock_timestamp()-interval '1 day',clock_timestamp()+interval '1 day');
INSERT INTO user_promocodes(user_id,promocode_id,assigned_at)
VALUES(2,1,clock_timestamp()-interval '1 hour');
"""
