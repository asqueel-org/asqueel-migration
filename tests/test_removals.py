"""Removal of tables, indexes and foreign keys on the five backends (allow_removals)."""

import pytest

from asqueel_migration import JsonStructureProducer, apply_migration, plan_migration

NO_DROP_CONSTRAINT = ('sqlite', 'duckdb')


def model(tables=('region', 'customer', 'note'), customer_index=True, customer_fk=True):
    definitions = {
        'region': {'name': 'region', 'pkey': 'id', 'columns': [
            {'name': 'id', 'dtype': 'I', 'notnull': True},
            {'name': 'name', 'dtype': 'A', 'size': ':40'},
        ]},
        'customer': {'name': 'customer', 'pkey': 'id', 'columns': [
            {'name': 'id', 'dtype': 'I', 'notnull': True},
            {'name': 'region_id', 'dtype': 'I'},
            {'name': 'name', 'dtype': 'A', 'size': ':40'},
        ], 'relations': [
            {'columns': ['region_id'], 'related_schema': 'alfa', 'related_table': 'region',
             'related_columns': ['id'], 'on_update': 'NO ACTION', 'on_delete': 'NO ACTION'},
        ] if customer_fk else [], 'indexes': [
            {'name': 'customer_name', 'columns': ['name']},
        ] if customer_index else []},
        'note': {'name': 'note', 'pkey': 'id', 'columns': [
            {'name': 'id', 'dtype': 'I', 'notnull': True},
            {'name': 'customer_id', 'dtype': 'I'},
        ], 'relations': [
            {'columns': ['customer_id'], 'related_schema': 'alfa', 'related_table': 'customer',
             'related_columns': ['id'], 'on_update': 'NO ACTION', 'on_delete': 'NO ACTION'},
        ]},
    }
    return JsonStructureProducer({'db': 'demo', 'schemas': [
        {'name': 'alfa', 'tables': [definitions[name] for name in tables]},
    ]}).get_json_struct()


def migrate(db, structure, **options):
    plan = plan_migration(db, structure, **options)
    return apply_migration(db, structure, expected_plan=plan['plan_id'], **options)


def populate(db):
    migrate(db, model())
    for sql in ("INSERT INTO alfa.region (id, name) VALUES (1, 'north')",
                "INSERT INTO alfa.customer (id, region_id, name) VALUES (10, 1, 'acme')",
                'INSERT INTO alfa.note (id, customer_id) VALUES (100, 10)'):
        db.adapter.execute(sql)


def dialect(db):
    return db.adapter.writer.__class__.__name__.removesuffix('Writer').lower()


def test_removals_need_allow_removals(backend_db):
    populate(backend_db)
    plan = plan_migration(backend_db, model(tables=('region',)))
    assert 'DROP' not in plan['sql']


def test_removed_index_is_dropped(backend_db):
    populate(backend_db)
    desired = model(customer_index=False)
    plan = plan_migration(backend_db, desired, allow_removals=True)
    assert 'DROP INDEX' in plan['sql']
    assert migrate(backend_db, desired, allow_removals=True)['verified']
    assert plan_migration(backend_db, desired, allow_removals=True)['empty']


def test_removed_foreign_key(backend_db):
    populate(backend_db)
    desired = model(customer_fk=False)
    plan = plan_migration(backend_db, desired, allow_removals=True)
    if dialect(backend_db) in NO_DROP_CONSTRAINT:
        assert [change['capability'] for change in plan['skipped_changes']] == ['drop_constraint']
        return
    assert not plan['skipped_changes']
    assert migrate(backend_db, desired, allow_removals=True)['verified']
    assert plan_migration(backend_db, desired, allow_removals=True)['empty']
    # Without the foreign key a customer can name a region that does not exist.
    backend_db.adapter.execute("INSERT INTO alfa.customer (id, region_id, name) VALUES (11, 99, 'free')")


def test_removed_tables_drop_in_dependency_order(backend_db):
    populate(backend_db)
    desired = model(tables=('region',))
    plan = plan_migration(backend_db, desired, allow_removals=True)
    sql = plan['sql']
    assert sql.index('"note"') < sql.index('"customer"')
    assert migrate(backend_db, desired, allow_removals=True)['verified']
    assert plan_migration(backend_db, desired, allow_removals=True)['empty']
    assert backend_db.execute('SELECT count(*) FROM alfa.region').fetchone()[0] == 1


def test_removed_table_referenced_by_a_kept_table(backend_db):
    populate(backend_db)
    backend_db.adapter.execute('DELETE FROM alfa.note')
    backend_db.adapter.execute('DELETE FROM alfa.customer')
    desired = model(tables=('customer', 'note'), customer_fk=False)
    plan = plan_migration(backend_db, desired, allow_removals=True)
    if dialect(backend_db) in NO_DROP_CONSTRAINT:
        assert [change['capability'] for change in plan['skipped_changes']] == [
            'drop_constraint', 'drop_constraint']
        assert 'DROP TABLE' not in plan['sql']
        return
    assert plan['sql'].index('DROP CONSTRAINT') < plan['sql'].index('DROP TABLE')
    assert migrate(backend_db, desired, allow_removals=True)['verified']
    assert plan_migration(backend_db, desired, allow_removals=True)['empty']


@pytest.mark.duckdb
def test_duckdb_table_removal_drops_the_serial_sequence(tmp_path):
    pytest.importorskip('duckdb', minversion='2.0')
    from asqueel_migration import database_for

    db = database_for('duckdb', {'dbname': str(tmp_path / 'demo.duckdb')}, application_schemas=['alfa'])
    try:
        with_serial = model()
        with_serial['root']['schemas']['alfa']['tables']['note']['columns']['id']['attributes']['dtype'] = 'serial'
        migrate(db, with_serial)
        assert db.execute('SELECT sequence_name FROM duckdb_sequences()').fetchall() == [('note_id_seq',)]
        desired = model(tables=('region', 'customer'))
        sql = plan_migration(db, desired, allow_removals=True)['sql']
        assert sql.index('DROP TABLE "alfa"."note"') < sql.index('DROP SEQUENCE')
        assert migrate(db, desired, allow_removals=True)['verified']
        assert db.execute('SELECT sequence_name FROM duckdb_sequences()').fetchall() == []
    finally:
        db.closeConnection()


@pytest.mark.parametrize('columns', [['units'], ['units', 'batch']])
def test_explicit_unique_index_converges(backend_db, columns):
    """The same physical UNIQUE must not be dropped and recreated on every plan."""
    from asqueel_migration import migrate, migration_plan

    table = {'name': 'inventory', 'pkey': 'id',
             'columns': [{'name': name, 'dtype': 'I'} for name in ('id', 'units', 'batch')],
             'indexes': [{'name': 'uq_units', 'columns': columns, 'unique': True}]}
    desired = JsonStructureProducer({'db': 'demo', 'schemas': [
        {'name': 'alfa', 'tables': [table]}]}).get_json_struct()
    plan = migration_plan(backend_db, desired)
    assert 'CREATE UNIQUE INDEX' in plan['sql']
    assert migrate(backend_db, desired, expected_plan=plan)['verified']
    for allow in (False, True):
        follow = migration_plan(backend_db, desired, allow_removals=allow)
        assert follow['empty'] and not follow['skipped'] and not follow['sql'].strip()
