import argparse
from datetime import datetime
import re
if __package__:
    from .db import ANALYTICS, run
else:
    from db import ANALYTICS, run


def report_sql(number):
    sections = re.split(r"^-- Отчёт: (\d+)\s*$", (ANALYTICS / "reports.sql").read_text(encoding="utf-8"), flags=re.M)
    return dict(zip(map(int, sections[1::2]), sections[2::2]))[number].strip().rstrip(";")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("number", type=int, choices=range(1,10))
    parser.add_argument("--from-ts", default="2025-01-01T00:00:00+03:00")
    parser.add_argument("--to-ts", default="2026-01-01T00:00:00+03:00")
    parser.add_argument("--min-rentals", type=int, default=1)
    args = parser.parse_args()
    start, end = map(datetime.fromisoformat, (args.from_ts,args.to_ts))
    if start.tzinfo is None or end.tzinfo is None or end <= start or args.min_rentals < 0:
        parser.error("Use an increasing interval with explicit offsets and a nonnegative threshold.")
    print(run(report_sql(args.number)+";", variables={"from_ts":args.from_ts, "to_ts":args.to_ts,
              "min_rentals":args.min_rentals}))
