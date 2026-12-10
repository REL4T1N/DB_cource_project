"""Изолированный воспроизводимый замер; рабочие схемы не читаются и не меняются."""
import argparse
import json
import os
from pathlib import Path
import sys
from time import perf_counter
from uuid import uuid4

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import event
from sqlalchemy.engine import Engine

from scripts.db import ANALYTICS, run
from scripts.generate_data import generate
from scripts.migrate import BASELINE_FILES, BASELINE_VERSION, MIGRATIONS, expected_checksums, read_sql

READ_INDEX_FILE = 'baseline/03_indexes.sql'
# This deliberately incomplete schema is private to the benchmark. No installer
# option can omit indexes, and no completed versions/ACL are recorded here.
BENCHMARK_FILES = tuple(f for f in BASELINE_FILES if f != READ_INDEX_FILE) + tuple(f for _, f in MIGRATIONS)


def benchmark(output):
    expected_checksums()
    output.mkdir(parents=True, exist_ok=True)
    schema = 'benchmark_' + uuid4().hex
    old_options = os.environ.get('PGOPTIONS')
    run(f'CREATE SCHEMA {schema};')
    try:
        os.environ['PGOPTIONS'] = ((old_options or '') + f' -c search_path={schema} -c timezone=Europe/Moscow').strip()
        # Only the three measured reading indexes are omitted. Integrity stays on.
        run('BEGIN;\n' + '\n'.join(read_sql(f) for f in BENCHMARK_FILES) + '\nCOMMIT;')
        statements = 0
        def count_statement(conn, cursor, statement, params, context, many):
            nonlocal statements
            statements += 1
        event.listen(Engine, 'before_cursor_execute', count_statement)
        began = perf_counter()
        try:
            generation = generate(100000, 42, 'load')
        finally:
            event.remove(Engine, 'before_cursor_execute', count_statement)
        generation.update(seconds=round(perf_counter()-began, 3), sql_statements=statements)
        params = dict(after_id=0, client_id=2, from_ts='2025-02-01T00:00:00+03:00',
                      to_ts='2025-02-02T00:00:00+03:00',
                      trip_from='2025-01-01T00:00:00+03:00', trip_to='2030-01-01T00:00:00+03:00')
        metadata = json.loads(run("""SELECT json_build_object(
            'version',version(),'rentals',(SELECT count(*) FROM rentals),
            'payments',(SELECT count(*) FROM payments),'vehicles',(SELECT count(*) FROM vehicles),
            'clients',(SELECT count(*) FROM users),'start_min',(SELECT min(start_time) FROM rentals),
            'start_max',(SELECT max(start_time) FROM rentals),
            'shared_buffers',current_setting('shared_buffers'), 'work_mem',current_setting('work_mem'),
            'random_page_cost',current_setting('random_page_cost'),'jit',current_setting('jit'));
            """, tuples=True))
        metadata.update(seed=42, profile='load', params=params, repetitions=3, warmups=1,
                        generation=generation, schema=schema,
                        schema_source=dict(baseline=BASELINE_VERSION, migrations=[v for v, _ in MIGRATIONS],
                                           omitted_indexes=READ_INDEX_FILE, ready_installation=False))
        queries = [q.strip() + ';' for q in (ANALYTICS / 'performance.sql').read_text(encoding='utf-8').split(';') if 'EXPLAIN (' in q]
        for phase in ('before', 'after'):
            if phase == 'after':
                run(read_sql(READ_INDEX_FILE))
            tables = run("SELECT tablename FROM pg_tables WHERE schemaname=current_schema();", tuples=True).splitlines()
            run('\n'.join(f'ANALYZE {t};' for t in tables))
            for i, query in enumerate(queries, 1):
                query = query.replace('EXPLAIN (ANALYZE, BUFFERS)', 'EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)')
                run(query, variables=params, tuples=True)  # одинаковый прогрев
                for repeat in range(1, 4):
                    plan = json.loads(run(query, variables=params, tuples=True))
                    (output / f'{phase}_{i}_{repeat}.json').write_text(json.dumps(plan, indent=2) + '\n')
            metadata[phase + '_indexes'] = json.loads(run("""SELECT json_agg(json_build_object(
                'name',indexrelname,'bytes',pg_relation_size(indexrelid),'definition',pg_get_indexdef(indexrelid))
                ORDER BY indexrelname) FROM pg_stat_user_indexes WHERE schemaname=current_schema();""", tuples=True))
        (output / 'metadata.json').write_text(json.dumps(metadata, indent=2) + '\n')
    finally:
        try:
            run(f'DROP SCHEMA {schema} CASCADE;')
        finally:
            if old_options is None:
                os.environ.pop('PGOPTIONS', None)
            else:
                os.environ['PGOPTIONS'] = old_options


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('docs/performance_sql'))
    benchmark(parser.parse_args().output)
