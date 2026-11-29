"""Plan lossless SQLite conversions using the live catalog and storage classes."""

import json
from importlib.resources import files

from ._sql import quote_identifier

AFFINITIES = {'I': 'INTEGER', 'L': 'INTEGER', 'R': 'REAL', 'N': 'NUMERIC',
              'T': 'TEXT', 'A': 'TEXT', 'C': 'TEXT'}


BACKUP_DEFAULT = 'NULL /* asqueel:conversion-backup */'


def conversion_plan(db, schema, table, columns, desired_names, *, force=False, backup=False):
    """Return the rebuild statements, the lost-value count per column and a blocking reason.

    Without force or backup, a lost value blocks the plan. With force, each lost
    value becomes NULL. With backup, each column with lost values also keeps its
    original values in <column>_bck.
    """
    query = files('asqueel_migration').joinpath('schemas/sqlite_conversion.sql').read_text()
    catalog = f'{quote_identifier(schema)}.sqlite_schema'
    # db.execute uses the application's persistent (possibly borrowed) connection.
    query = query.replace('__CATALOG__', catalog)
    args = (schema, table, json.dumps(columns))
    names = json.dumps(list(desired_names))
    losses = {}
    if force or backup:
        for kind, sql, column in db.execute(query, (*args, None, names, int(backup))).fetchall():
            if kind == 'blocked':
                return [], {}, sql
            count = db.execute(sql).fetchone()[0]
            if count:
                losses[column] = count

    statements = []
    for kind, sql, _ in db.execute(query, (*args, json.dumps(losses), names, int(backup))).fetchall():
        if kind == 'blocked':
            return [], {}, sql
        if kind == 'probe':
            if db.execute(sql).fetchone()[0]:
                return [], {}, 'conversion would lose values'
        elif kind == 'sql':
            statements.append(sql)
    return statements, losses, None
