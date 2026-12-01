"""Columns with a DEFAULT on SQL Server and MySQL.

SQL Server stores a default as a constraint. It refuses DROP COLUMN and a
type change while the constraint exists, so the migration drops it first.
MySQL refuses a literal default on text, blob and json: the migration
writes an expression default.
"""

import pytest

from asqueel_migration import JsonStructureProducer, apply_migration, plan_migration


def model(*columns):
    return JsonStructureProducer({'db': 'demo', 'schemas': [{'name': 'alfa', 'tables': [
        {'name': 'item', 'pkey': 'id', 'columns': [
            {'name': 'id', 'dtype': 'I', 'notnull': True}, *columns]},
    ]}]}).get_json_struct()


def migrate(db, structure, **options):
    plan = plan_migration(db, structure, **options)
    assert not plan['skipped_changes']
    return apply_migration(db, structure, expected_plan=plan['plan_id'], **options)


def default_count(db, column):
    return db.execute(
        'SELECT count(*) FROM sys.default_constraints dc JOIN sys.columns c '
        'ON c.object_id = dc.parent_object_id AND c.column_id = dc.parent_column_id '
        f"WHERE c.object_id = OBJECT_ID('alfa.item') AND c.name = '{column}'").fetchone()[0]


MSSQL = pytest.mark.parametrize('backend_db', [pytest.param('mssql', marks=pytest.mark.mssql)], indirect=True)
MYSQL = pytest.mark.parametrize('backend_db', [pytest.param('mysql', marks=pytest.mark.mysql)], indirect=True)


@MSSQL
def test_mssql_removed_column_with_default(backend_db):
    migrate(backend_db, model({'name': 'qty', 'dtype': 'I', 'sqldefault': '0'}))
    backend_db.adapter.execute('INSERT INTO alfa.item (id) VALUES (1)')
    assert migrate(backend_db, model(), allow_removals=True)['verified']
    assert plan_migration(backend_db, model(), allow_removals=True)['empty']


@MSSQL
def test_mssql_type_conversion_keeps_the_default(backend_db):
    migrate(backend_db, model({'name': 'qty', 'dtype': 'I', 'sqldefault': '0'}))
    backend_db.adapter.execute('INSERT INTO alfa.item (id, qty) VALUES (1, 7)')
    desired = model({'name': 'qty', 'dtype': 'L', 'sqldefault': '0'})
    assert migrate(backend_db, desired)['verified']
    assert plan_migration(backend_db, desired)['empty']
    assert default_count(backend_db, 'qty') == 1
    backend_db.adapter.execute('INSERT INTO alfa.item (id) VALUES (2)')
    rows = backend_db.execute('SELECT id, qty FROM alfa.item ORDER BY id').fetchall()
    assert [tuple(row) for row in rows] == [(1, 7), (2, 0)]


@MSSQL
def test_mssql_empty_column_rebuild_with_default(backend_db):
    migrate(backend_db, model({'name': 'due', 'dtype': 'D', 'sqldefault': "'2020-01-01'"}))
    desired = model({'name': 'due', 'dtype': 'I', 'sqldefault': '0'})
    assert migrate(backend_db, desired)['verified']
    assert plan_migration(backend_db, desired)['empty']
    assert default_count(backend_db, 'due') == 1


@MYSQL
@pytest.mark.parametrize('dtype, default', [('T', "'x'"), ('O', "'x'"), ('jsonb', "'{}'")])
def test_mysql_new_table_with_text_default(backend_db, dtype, default):
    desired = model({'name': 'note', 'dtype': dtype, 'notnull': True, 'sqldefault': default})
    assert migrate(backend_db, desired)['verified']
    backend_db.adapter.execute('INSERT INTO alfa.item (id) VALUES (1)')
    assert backend_db.execute('SELECT count(*) FROM alfa.item WHERE note IS NOT NULL').fetchone()[0] == 1


@MYSQL
@pytest.mark.parametrize('dtype, default', [('T', "'x'"), ('O', "'x'"), ('jsonb', "'{}'")])
def test_mysql_added_column_with_text_default(backend_db, dtype, default):
    migrate(backend_db, model())
    backend_db.adapter.execute('INSERT INTO alfa.item (id) VALUES (1)')
    desired = model({'name': 'note', 'dtype': dtype, 'notnull': True, 'sqldefault': default})
    assert migrate(backend_db, desired)['verified']
    assert backend_db.execute('SELECT count(*) FROM alfa.item WHERE note IS NOT NULL').fetchone()[0] == 1
