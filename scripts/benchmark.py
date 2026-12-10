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

from scripts.db import SQL, run
from scripts.generate_data import generate
from scripts.legacy_schema import MIGRATIONS


def benchmark(output):
    output.mkdir(parents=True, exist_ok=True)
    schema = 'benchmark_' + uuid4().hex
    old_options = os.environ.get('PGOPTIONS')
    run(f'CREATE SCHEMA {schema};')
    try:
        os.environ['PGOPTIONS'] = f'-c search_path={schema} -c timezone=Europe/Moscow'
        # Только индексы чтения 11 исключены; все ключи целостности остаются.
        run('BEGIN;\n' + '\n'.join((SQL / f).read_text() for f in MIGRATIONS
                                    if f != '11_indexes.sql') + '\nCOMMIT;')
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
                        generation=generation)
        queries = [q.strip() + ';' for q in (SQL / '12_performance.sql').read_text().split(';') if 'EXPLAIN (' in q]
        for phase in ('before', 'after'):
            if phase == 'after':
                run((SQL / '11_indexes.sql').read_text())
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
        run(f'DROP SCHEMA {schema} CASCADE;')
        if old_options is None:
            os.environ.pop('PGOPTIONS', None)
        else:
            os.environ['PGOPTIONS'] = old_options


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('docs/performance_plans'))
    benchmark(parser.parse_args().output)
