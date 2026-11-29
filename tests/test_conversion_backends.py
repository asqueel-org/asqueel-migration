"""The conversion loss rule with the same cases on the five backends.

A value is lost when the inverse conversion does not give it back. The
default mode blocks, force writes NULL, backup also keeps the original value
in ``<column>_bck``. A value is never rounded.
"""

import pytest

from asqueel_migration import (
    JsonStructureProducer,
    MigrationExecutionError,
    SqlMigrator,
    apply_migration,
    plan_migration,
)
from asqueel_migration.exceptions import SqlMigrationError


def model(dtype='T', size=None, notnull=False, sqldefault=None):
    value: dict[str, object] = {'name': 'value', 'dtype': dtype}
    if size:
        value['size'] = size
    if notnull:
        value['notnull'] = True
    if sqldefault:
        value['sqldefault'] = sqldefault
    return JsonStructureProducer({'db': 'demo', 'schemas': [{'name': 'alfa', 'tables': [
        {'name': 'loose', 'pkey': 'id', 'columns': [{'name': 'id', 'dtype': 'I', 'notnull': True}, value]},
    ]}]}).get_json_struct()


def migrate(db, structure, **options):
    plan = plan_migration(db, structure, **options)
    return apply_migration(db, structure, expected_plan=plan['plan_id'], **options)


def fill(db, structure, *values):
    migrate(db, structure)
    rows = ', '.join(f'({number}, {value})' for number, value in enumerate(values, 1))
    db.adapter.execute(f'INSERT INTO alfa.loose (id, value) VALUES {rows}')


def values(db, column='value'):
    rows = db.execute(f'SELECT {column} FROM alfa.loose ORDER BY id').fetchall()
    db.commit()
    return [row[0] if len(row) == 1 else tuple(row) for row in rows]


def capabilities(plan):
    return [change['capability'] for change in plan['skipped_changes']]


def dialect(db):
    return db.adapter.writer.__class__.__name__.removesuffix('Writer').lower()


@pytest.mark.parametrize('options', [{}, {'force': True}, {'backup': True}])
def test_exact_conversion_runs_in_every_mode(backend_db, options):
    fill(backend_db, model('T'), "'42'", 'NULL')
    result = migrate(backend_db, model('I'), **options)
    assert result['verified'] and result['backups'] == {}
    assert values(backend_db) == [42, None]


@pytest.mark.parametrize('value', ["'0042'", "'abc'"])
def test_lost_value_blocks_by_default(backend_db, value):
    fill(backend_db, model('T'), value)
    plan = plan_migration(backend_db, model('I'))
    assert capabilities(plan) == ['lossless_column_conversion']
    with pytest.raises(SqlMigrationError, match='conversion would lose values'):
        apply_migration(backend_db, model('I'), expected_plan=plan['plan_id'])


def test_force_sets_lost_values_to_null(backend_db):
    fill(backend_db, model('T'), "'0042'", "'42'", "'abc'", 'NULL')
    result = migrate(backend_db, model('I'), force=True)
    assert result['verified'] and result['backups'] == {}
    assert values(backend_db) == [None, 42, None, None]


def test_backup_keeps_originals_and_survives_removals(backend_db):
    fill(backend_db, model('T'), "'0042'", "'42'")
    result = migrate(backend_db, model('I'), backup=True, allow_removals=True)
    assert result['verified']
    assert result['backups']['alfa.loose.value']['lost_values'] == 1
    assert values(backend_db, 'value, value_bck') == [(None, '0042'), (42, '42')]
    assert plan_migration(backend_db, model('I'), allow_removals=True)['empty']


def test_numeric_scale_reduction_is_never_rounded(backend_db):
    if dialect(backend_db) == 'sqlite':
        pytest.skip('SQLite does not enforce a numeric scale')
    fill(backend_db, model('N', '10,2'), '42.50', '42.00')
    assert capabilities(plan_migration(backend_db, model('N', '10,0'))) == ['lossless_column_conversion']
    assert migrate(backend_db, model('N', '10,0'), force=True)['verified']
    assert values(backend_db) == [None, 42]


def test_text_length_reduction_follows_the_loss_rule(backend_db):
    if dialect(backend_db) in ('sqlite', 'duckdb'):
        pytest.skip('SQLite and DuckDB do not enforce a text length')
    fill(backend_db, model('A', '0:10'), "'abcdef'", "'abc'")
    assert capabilities(plan_migration(backend_db, model('A', '0:3'))) == ['lossless_column_conversion']
    assert migrate(backend_db, model('A', '0:3'), force=True)['verified']
    assert values(backend_db) == [None, 'abc']


def test_not_null_column_blocks_a_lossy_conversion(backend_db):
    fill(backend_db, model('T', notnull=True), "'abc'")
    plan = plan_migration(backend_db, model('I', notnull=True), force=True)
    assert any('NOT NULL prevents replacing incompatible values' in warning for warning in plan['skipped'])


def test_exact_conversion_keeps_not_null_and_default(backend_db):
    if dialect(backend_db) == 'duckdb':
        pytest.skip('DuckDB refuses a type change on a column with a default dependency')
    fill(backend_db, model('A', '0:10', notnull=True, sqldefault="'7'"), "'42'")
    desired = model('A', '0:20', notnull=True, sqldefault="'7'")
    assert migrate(backend_db, desired)['verified']
    assert plan_migration(backend_db, desired)['empty']


def test_loss_count_change_after_planning_stops_before_values_change(backend_db):
    fill(backend_db, model('T'), "'001'", "'2'")
    migrator = SqlMigrator(backend_db, structure=model('I'), force=True)
    migrator.prepareMigrationCommands()
    backend_db.adapter.execute("UPDATE alfa.loose SET value = '002' WHERE id = 2")
    with pytest.raises(MigrationExecutionError):
        migrator.applyChanges()
    # The check runs before any value changes, on every dialect.
    assert values(backend_db) == ['001', '002']


def test_conversion_of_an_indexed_column(backend_db):
    fill(backend_db, model('A', '0:40'), "'42'")
    backend_db.adapter.execute('CREATE INDEX alfa.loose_value ON loose (value)' if dialect(backend_db) == 'sqlite'
                               else 'CREATE INDEX loose_value ON alfa.loose (value)')
    plan = plan_migration(backend_db, model('I'))
    if dialect(backend_db) in ('duckdb', 'mssql'):
        assert capabilities(plan) == ['alter_column_type']
        assert 'cannot change the column type' in plan['skipped'][0]
        return
    assert migrate(backend_db, model('I'))['verified']
    assert values(backend_db) == [42]
