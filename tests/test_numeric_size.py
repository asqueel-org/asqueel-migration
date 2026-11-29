"""An N column without size keeps every decimal and converges on the five backends (#34)."""

from decimal import Decimal

import pytest

from asqueel_migration import JsonStructureProducer, apply_migration, plan_migration


def model():
    return JsonStructureProducer({'db': 'demo', 'schemas': [{'name': 'alfa', 'tables': [
        {'name': 'invoice', 'pkey': 'id', 'columns': [
            {'name': 'id', 'dtype': 'I', 'notnull': True}, {'name': 'total', 'dtype': 'N'},
        ]},
    ]}]}).get_json_struct()


def migrate(db, structure):
    plan = plan_migration(db, structure)
    return apply_migration(db, structure, expected_plan=plan['plan_id'])


def dialect(db):
    return db.adapter.writer.__class__.__name__.removesuffix('Writer').lower()


def totals(db):
    rows = db.execute('SELECT total FROM alfa.invoice ORDER BY id').fetchall()
    db.commit()
    return [Decimal(str(row[0])) for row in rows]


def test_numeric_without_size_keeps_decimals_and_converges(backend_db):
    assert migrate(backend_db, model())['verified']
    assert plan_migration(backend_db, model())['empty']
    backend_db.adapter.execute('INSERT INTO alfa.invoice (id, total) VALUES (1, 2.5), (2, 1234.0123456789)')
    assert totals(backend_db) == [Decimal('2.5'), Decimal('1234.0123456789')]


@pytest.mark.parametrize(('backend', 'bare_type'), [('mysql', 'decimal'), ('mssql', 'numeric')])
def test_existing_bare_numeric_column_widens_without_loss(backend_db, backend, bare_type):
    if dialect(backend_db) != backend:
        pytest.skip(f'{bare_type} without size is the {backend} case')
    migrate(backend_db, JsonStructureProducer({'db': 'demo', 'schemas': [{'name': 'alfa', 'tables': []}]})
            .get_json_struct())
    backend_db.adapter.execute(f'CREATE TABLE alfa.invoice (id int NOT NULL PRIMARY KEY, total {bare_type})')
    backend_db.adapter.execute('INSERT INTO alfa.invoice (id, total) VALUES (1, 3)')
    plan = plan_migration(backend_db, model())
    assert not plan['skipped_changes'] and plan['sql']
    assert migrate(backend_db, model())['verified']
    assert plan_migration(backend_db, model())['empty']
    assert totals(backend_db) == [Decimal('3')]
