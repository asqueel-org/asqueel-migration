"""PostgreSQL function and table trigger contract."""
from uuid import uuid4

import pytest

from asqueel_migration import (
    JsonStructureProducer,
    MigrationExecutionError,
    StructureValidator,
    apply_migration,
    database_for,
    plan_migration,
)
from asqueel_migration.exceptions import SqlValidationError


@pytest.fixture
def database(pg_server):
    import psycopg
    from psycopg import sql

    name = 'test_programs_' + uuid4().hex[:12]
    db = database_for('postgres', dict(pg_server, dbname=name), application_schemas=['app', 'logic'])
    try:
        yield db
    finally:
        db.closeConnection()
        with psycopg.connect(**pg_server, dbname='postgres', autocommit=True) as conn:
            conn.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))


def model():
    return JsonStructureProducer({'db': 'demo', 'schemas': [
        {'name': 'app', 'tables': [{'name': 'posts', 'pkey': 'id',
            'columns': [{'name': 'id', 'dtype': 'I'}, {'name': 'value'}],
            'triggers': [{'name': 'set title', 'timing': 'BEFORE', 'events': ['UPDATE', 'INSERT'],
                          'arguments': ["a'b", ''], 'function_name': 'stamp', 'function_schema': 'logic',
                          'on_change_sql': "INSERT INTO app.posts VALUES (1, 'ok') ON CONFLICT DO NOTHING;"}]}]},
        {'name': 'logic', 'functions': [
            {'name': 'stamp', 'return_type': 'trigger',
             'body': "BEGIN NEW.value := TG_ARGV[0] || NEW.value; RETURN NEW; END;"},
            {'name': 'same', 'arguments': 'integer', 'language': 'sql', 'return_type': 'integer',
             'body': 'SELECT $1', 'volatility': 'immutable'},
            {'name': 'same', 'arguments': 'value text', 'identity_arguments': 'text', 'language': 'sql',
             'return_type': 'text', 'body': 'SELECT value'}]}
    ]}).get_json_struct()


def parts(structure):
    schemas = structure['root']['schemas']
    return schemas['logic']['functions'], schemas['app']['tables']['posts']['triggers']


def apply(db, schema, **options):
    plan = plan_migration(db, schema, **options)
    result = apply_migration(db, schema, expected_plan=plan['plan_id'], **options)
    assert result['verified'], result['remaining']
    return result['sql']


def test_validation():
    schema = model()
    assert StructureValidator().validate(schema) == schema
    funcs, triggers = parts(schema)
    funcs['same(integer)']['attributes']['security'] = 'BAD'
    triggers['set title']['attributes']['events'] = ['TRUNCATE']
    with pytest.raises(SqlValidationError, match='security') as exc:
        StructureValidator().validate(schema)
    assert 'events' in str(exc.value)


@pytest.mark.postgresql
def test_lifecycle(database):
    schema = model()
    funcs, triggers = parts(schema)
    sql = apply(database, schema)
    assert sql.index('CREATE TABLE') < sql.index('CREATE FUNCTION') < sql.index('CREATE TRIGGER')
    assert plan_migration(database, schema)['empty']
    with database.adapter.connect() as conn:
        assert conn.execute("SELECT logic.same(3), logic.same(value) FROM app.posts").fetchone() == (3, "a'bok")
    funcs['same(text)']['attributes'].update(volatility='STABLE', security='DEFINER')
    sql = apply(database, schema)
    assert sql.count('ALTER FUNCTION') == 1
    assert 'INSERT INTO app.posts' not in sql
    funcs['stamp()']['attributes']['body'] = 'BEGIN RETURN NEW; END;'
    sql = apply(database, schema)
    assert 'CREATE OR REPLACE FUNCTION' in sql and 'INSERT INTO app.posts' in sql
    assert 'CREATE TRIGGER' not in sql
    triggers['set title']['attributes'].update(events=['INSERT'], condition='new.id > 0', enabled='D')
    sql = apply(database, schema)
    assert sql.count('DROP TRIGGER') == sql.count('CREATE TRIGGER') == 1
    assert 'DISABLE TRIGGER' in sql
    triggers.clear()
    funcs.pop('stamp()')
    assert plan_migration(database, schema)['empty']
    sql = apply(database, schema, allow_removals=True)
    assert sql.index('DROP TRIGGER') < sql.index('DROP FUNCTION')
    assert 'same' not in sql


@pytest.mark.postgresql
def test_existing_table_and_atomic_hook(database):
    schema = model()
    funcs, triggers = parts(schema)
    trigger = triggers.pop('set title')
    apply(database, schema)
    triggers['set title'] = trigger
    trigger['on_change_sql'] = 'SELECT 1 / 0'
    with pytest.raises(MigrationExecutionError, match='division by zero'):
        apply(database, schema)
    assert 'CREATE TRIGGER' in plan_migration(database, schema)['sql']
    trigger.pop('on_change_sql')
    apply(database, schema)
    del schema['root']['schemas']['logic']['functions']
    del schema['root']['schemas']['app']['tables']['posts']['triggers']
    assert plan_migration(database, schema, allow_removals=True)['empty']


def test_unsupported(tmp_path):
    db = database_for('sqlite', {'dbname': str(tmp_path / 'db.sqlite')}, application_schemas=['app', 'logic'])
    try:
        plan = plan_migration(db, model())
        assert {'functions', 'triggers'} <= {s['capability'] for s in plan['skipped_changes']}
    finally:
        db.closeConnection()



def test_xml_roundtrip():
    from asqueel_migration import XmlStructureProducer, struct_to_xml

    schema = model()
    assert XmlStructureProducer(struct_to_xml(schema)).get_json_struct() == schema
    funcs, triggers = parts(schema)
    funcs.clear()
    triggers.clear()
    schema['root']['program_prefix'] = 'app_'
    assert XmlStructureProducer(struct_to_xml(schema)).get_json_struct() == schema


@pytest.mark.postgresql
def test_statement_trigger_and_scope(database):
    schema = model()
    funcs, triggers = parts(schema)
    triggers['set title']['attributes'].update(events=['TRUNCATE'], for_each='STATEMENT', timing='AFTER')
    funcs['stamp()']['attributes']['body'] = 'BEGIN RETURN NULL; END;'
    apply(database, schema)
    schema['root']['program_prefix'] = 'stamp'
    funcs.clear()
    triggers.clear()
    sql = plan_migration(database, schema, allow_removals=True)['sql']
    assert 'DROP FUNCTION' in sql and 'same' not in sql and 'DROP TRIGGER' not in sql
    # A caller cannot silently cascade to an unrelated dependent trigger.
    with pytest.raises(MigrationExecutionError):
        apply(database, schema, allow_removals=True)


@pytest.mark.postgresql
def test_return_type_change(database):
    schema = model()
    apply(database, schema)
    funcs, _ = parts(schema)
    funcs['same(integer)']['attributes'].update(return_type='bigint', body='SELECT $1::bigint')
    assert plan_migration(database, schema)['skipped']
    sql = apply(database, schema, allow_removals=True)
    assert sql.index('DROP FUNCTION') < sql.index('CREATE FUNCTION')


@pytest.mark.postgresql
def test_unmodeled_settings_and_quoted_function(database):
    schema = model()
    apply(database, schema)
    database.adapter.execute("""
        CREATE FUNCTION logic.protected() RETURNS integer LANGUAGE sql
            SET search_path TO pg_catalog AS 'SELECT 1';
        CREATE FUNCTION logic."other(name)"() RETURNS integer LANGUAGE sql AS 'SELECT 2';
    """)
    sql = apply(database, schema, allow_removals=True)
    assert 'DROP FUNCTION "logic"."other(name)"()' in sql
    assert 'protected' not in sql
    with database.adapter.connect() as conn:
        assert conn.execute("SELECT logic.protected()").fetchone() == (1,)
