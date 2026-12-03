import argparse
import csv
import io
import re
from pathlib import Path
from db import SQL, run, transaction

HEADER = ["model_id","plate","vin","manufacture_year","fuel_type","fuel_level","kilometrage","commissioned_at"]


def import_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as source:
        reader = csv.reader(source, strict=True)
        if next(reader, None) != HEADER:
            raise ValueError("Unexpected header; expected " + ",".join(HEADER))
        stream = io.StringIO(newline="")
        writer = csv.writer(stream, quoting=csv.QUOTE_ALL)
        for number, row in enumerate(reader, 2):
            if len(row) != len(HEADER) or any("\n" in item or "\r" in item for item in row):
                raise ValueError(f"CSV record {number}: expected eight single-line fields")
            if not row[-1].endswith("Z") and not re.search(r"[+-]\d{2}:\d{2}$", row[-1]):
                raise ValueError(f"CSV record {number}: commissioned_at requires a UTC offset")
            writer.writerow(row)
    body = (SQL / "04_import.sql").read_text(encoding="utf-8")
    copy = "\\copy vehicle_csv(" + ",".join(HEADER) + ") FROM PSTDIN WITH (FORMAT csv)"
    run(transaction(body.replace("-- Загрузка строк CSV", copy)), data=stream.getvalue().encode("utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("file")
    import_csv(parser.parse_args().file)
    print("Import committed.")
