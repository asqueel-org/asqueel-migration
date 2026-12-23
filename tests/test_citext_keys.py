"""Both ends of logical and physical keys require case-sensitive equality."""
from uuid import uuid4

import pytest

from asqueel_migration import (
    JsonStructureProducer,
    StructureValidator,
    apply_migration,
    database_for,
    plan_migration,
)
from asqueel_migration.exceptions import SqlMigrationError, SqlValidationError
from asqueel_migration.structures import new_relation_item


def model():
    return JsonStructureProducer({'db': 'example', 'schemas': [{'name': 'app', 'tables': [
        {'name': name, 'columns': [{'name': field, 'dtype': 'T'} for field in ('id', 'code', 'note')]}
        for name in ('parent', 'child')
    ]}]}).get_json_struct()


def with_keys():
    target = model()
    tables = target['root']['schemas']['app']['tables']
    tables['parent']['attributes']['pkeys'] = 'id,code'
    relation = new_relation_item('app', 'child', ['id', 'code'], attributes={
        'constraint_type': 'FOREIGN KEY', 'related_schema': 'app',
        'related_table': 'parent', 'related_columns': ['id', 'code']})
    tables['child']['relations'][relation['entity_name']] = relation
    return target


@pytest.mark.parametrize('name', ['parent', 'child'])
def test_declared_composite_key(name):
    target = with_keys()
    tables = target['root']['schemas']['app']['tables']
    tables[name]['columns']['code']['attributes']['sql_type'] = 'public."CiTeXt"'
    with pytest.raises(SqlValidationError, match=rf'app\.{name}\.code: citext'):
        StructureValidator().validate(target)


def test_virtual_key_hint():
    target = model()
    table = target['root']['schemas']['app']['tables']['child']
    table['columns']['note']['attributes']['sql_type'] = 'citext'
    StructureValidator().validate(target)
    table['attributes']['relation_keys'] = ['missing']
    with pytest.raises(SqlValidationError, match='unknown relation key'):
        StructureValidator().validate(target)
    table['attributes']['relation_keys'] = ['note']
    with pytest.raises(SqlValidationError, match='virtual relations'):
        StructureValidator().validate(target)


@pytest.fixture
def live(pg_server):
    import psycopg
    from psycopg import sql

    name = 'test_key_' + uuid4().hex[:12]
    with psycopg.connect(**pg_server, dbname='postgres', autocommit=True) as admin:
        admin.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(name)))
        db = database_for('postgres', dict(pg_server, dbname=name), application_schemas=['app'])
        try:
            with psycopg.connect(**pg_server, dbname=name, autocommit=True) as conn:
                conn.execute('CREATE EXTENSION citext')
                apply_migration(db, model())
                yield db, conn
        finally:
            db.closeConnection()
            admin.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))


@pytest.mark.postgresql
def test_physical_type_checked_before_plan_and_apply(live):
    db, conn = live
    target = model()
    attrs = target['root']['schemas']['app']['tables']['child']['attributes']
    conn.execute('ALTER TABLE app.child ALTER COLUMN code TYPE citext')
    assert plan_migration(db, target)['empty']
    attrs['relation_keys'] = ['code']
    for action in (plan_migration, apply_migration):
        with pytest.raises(SqlMigrationError, match=r'app.child.code: citext'):
            action(db, target, force=True)
    assert attrs['relation_keys'] == ['code']
    with pytest.raises(SqlMigrationError, match=r'app.child.code: citext'):
        plan_migration(db, with_keys())
    conn.execute('ALTER TABLE app.child ALTER COLUMN code TYPE text')
    assert plan_migration(db, target)['empty']
    conn.execute('ALTER TABLE app.parent ALTER COLUMN code TYPE citext')
    with pytest.raises(SqlMigrationError, match=r'app.parent.code: citext'):
        plan_migration(db, with_keys())
    conn.execute('ALTER TABLE app.parent ADD PRIMARY KEY (id,code)')
    with pytest.raises(SqlMigrationError, match=r'app.parent.code: citext'):
        plan_migration(db, target, allow_removals=True)
