import argparse
from db import SQL, run, transaction

# Хеш для демонстрационных учётных записей. Пароль для входа в набор данных не включён.
FIXTURE_HASH = '$argon2id$v=19$m=65536,t=3,p=4$kQiE+hrSzPloM9JRRB+4dQ$bkGQH1CIlc0K+GJaPRL994B6lIzGkpJK6uTxqphigp0'


def generate(count, seed, profile='demo'):
    if count < 1000 or not 0 <= seed <= 2**31-1:
        raise ValueError("count >= 1000; seed must be a non-negative int32")
    if profile not in ("demo", "load"):
        raise ValueError("unrecognized profile")
    if profile == "load" and count < 100000:
        raise ValueError("load requires at least 100000 completed trips")
    body = (SQL / "03_seed.sql").read_text(encoding="utf-8")
    run(transaction(body), variables={"trip_count": count, "fixture_seed": seed,
                                      "fixture_hash": FIXTURE_HASH})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["demo", "load"], default="demo")
    parser.add_argument("--count", type=int)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    size = args.count if args.count is not None else (100000 if args.profile == "load" else 1000)
    if args.profile == "load" and size < 100000:
        parser.error("load requires at least 100000 trips")
    generate(size, args.seed, args.profile)
    print(f"Generated {size} completed trips and their payments.")
