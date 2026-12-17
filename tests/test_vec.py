"""Regression coverage for PostgreSQL pgvector dimensions."""
from uuid import uuid4

import pytest

from asqueel_migration import (
    JsonStructureProducer,
    StaleMigrationPlan,
    StructureValidator,
    UnsupportedMigration,
    XmlStructureProducer,
    apply_migration,
    database_for,
    plan_migration,
    struct_to_xml,
)
from asqueel_migration.exceptions import SqlMigrationError, SqlValidationError
from asqueel_migration.writers.pg_writer import PgWriter


def model(size=None, indexes=None):
    columns = [{'name': 'embedding', 'dtype': 'VEC', 'size': size},
               {'name': 'other', 'dtype': 'VEC'}]
    return JsonStructureProducer({
        'db': 'example', 'extensions': ['vector'],
        'schemas': [{'name': 'app', 'tables': [{'name': 'items', 'columns': columns, 'indexes': indexes or []}]}]
    }).get_json_struct()


def attrs(structure, field='embedding'):
    return structure['root']['schemas']['app']['tables']['items']['columns'][field]['attributes']


def test_vector_dimension_is_not_character_length():
    writer = PgWriter()
    assert writer.column_sql_type('VEC') == 'vector'
    assert writer.column_sql_type('VEC', '1024') == 'vector(1024)'
    assert writer.column_sql_definition('embedding', 'VEC', 3) == '"embedding" vector(3)'
    assert writer.column_sql_type('VEC', '16000') == 'vector(16000)'
    assert writer.column_sql_type('C', '8') == 'character(8)'
    assert writer.column_sql_type('A', ':8') == 'character varying(8)'
    assert writer.column_sql_type('N', '8,2') == 'numeric(8,2)'
    desired = model(1024)
    assert attrs(desired) == {'dtype': 'VEC', 'size': '1024'}
    assert attrs(desired, 'other') == {'dtype': 'VEC'}
    assert StructureValidator().validate(desired) == desired
    assert XmlStructureProducer(struct_to_xml(desired)).get_json_struct() == desired


@pytest.mark.parametrize('bad', ['0', 0, False, '-1', '16001', ':1024', '0:3', '3,2', '1.5', '3) --'])
def test_invalid_dimension(bad):
    with pytest.raises(ValueError, match='VEC'):
        PgWriter().column_sql_type('VEC', bad)
    with pytest.raises(ValueError, match='VEC'):
        model(bad)
    raw = model()
    attrs(raw)['size'] = bad
    with pytest.raises(SqlValidationError, match='VEC'):
        StructureValidator().validate(raw)


def test_vector_unsupported_backend(tmp_path):
    db = database_for('sqlite', {'dbname': str(tmp_path / 'test.sqlite')}, application_schemas=['app'])
    try:
        with pytest.raises(SqlMigrationError, match='VEC'):
            plan_migration(db, model('3'))
    finally:
        db.closeConnection()


@pytest.fixture
def database(pg_server):
    import psycopg
    from psycopg import sql

    name = 'test_vec_' + uuid4().hex[:12]
    with psycopg.connect(**pg_server, dbname='postgres', autocommit=True) as conn:
        if not conn.execute("SELECT 1 FROM pg_available_extensions WHERE name='vector'").fetchone():
            pytest.skip('pgvector is not installed on this PostgreSQL server')
        db = database_for('postgres', dict(pg_server, dbname=name), application_schemas=['app'])
        try:
            yield db
        finally:
            db.closeConnection()
            conn.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))


def apply(db, size):
    desired = model(size)
    plan = plan_migration(db, desired)
    result = apply_migration(db, desired, expected_plan=plan['plan_id'])
    assert result['verified'], result['remaining']
    assert plan_migration(db, desired)['empty']
    return plan['sql']


@pytest.mark.postgresql
def test_vector_roundtrip_and_resize(database):
    ddl = apply(database, '1024')
    assert 'vector(1024)' in ddl
    live = database.adapter.reader.get_json_struct(database.get_dbname(), schemas=['app'])
    assert attrs(live) == {'dtype': 'VEC', 'size': '1024'}
    assert attrs(live, 'other') == {'dtype': 'VEC'}
    assert 'vector(3)' in apply(database, '3')
    database.adapter.execute("INSERT INTO app.items (embedding) VALUES ('[1,2,3]'), (NULL)")
    apply(database, None)
    apply(database, '3')
    with database.adapter.connect() as conn:
        assert conn.execute('SELECT embedding::text FROM app.items WHERE embedding IS NOT NULL').fetchone() == ('[1,2,3]',)


@pytest.mark.postgresql
def test_incompatible_vector_dimensions_do_not_modify_data(database):
    apply(database, None)
    database.adapter.execute("INSERT INTO app.items (embedding) VALUES ('[1,2,3]'), ('[1,2]')")
    for mode in ({}, {'force': True}, {'backup': True}):
        plan = plan_migration(database, model('3'), **mode)
        assert plan['skipped'] and 'ALTER COLUMN' not in plan['sql']
        with pytest.raises(UnsupportedMigration, match='dimension'):
            apply_migration(database, model('3'), expected_plan=plan['plan_id'], **mode)
    with database.adapter.connect() as conn:
        assert conn.execute('SELECT vector_dims(embedding) FROM app.items ORDER BY 1').fetchall() == [(2,), (3,)]


def test_create_extension_before_vector_table_without_live_server(monkeypatch):
    db = database_for('postgres', {'dbname': 'example'}, application_schemas=['app'])
    monkeypatch.setattr(db.adapter.reader, 'get_json_struct', lambda *args, **kwargs: {})
    plan = plan_migration(db, model('1024'))
    sql = plan['sql']
    assert sql.index('CREATE DATABASE') < sql.index('CREATE EXTENSION IF NOT EXISTS "vector"')
    assert sql.index('CREATE EXTENSION') < sql.index('CREATE TABLE')
    assert '"embedding" vector(1024)' in sql


def test_read_vector_dimensions_without_live_server(monkeypatch):
    from asqueel_migration.readers.pg_reader import PgReader

    reader = PgReader()
    rows = [('app', 'items', name, 'vector', dimension, 'YES', None, None, None,
             'NEVER', None, None, None) for name, dimension in [('a', 1024), ('b', None)]]
    monkeypatch.setattr(reader, '_fetch', lambda *args: rows)
    columns = reader.fetch_base_structure(['app'])
    assert [(c['dtype'], c.get('size')) for c in columns] == [('VEC', '1024'), ('VEC', None)]


@pytest.mark.postgresql
def test_existing_dimension_is_exact_not_a_maximum(database):
    apply(database, '3')
    database.adapter.execute("INSERT INTO app.items (embedding) VALUES ('[1,2,3]')")
    for size in ('2', '4'):
        plan = plan_migration(database, model(size))
        assert plan['skipped'] and 'ALTER COLUMN' not in plan['sql']
    assert plan_migration(database, model('3'))['empty']


@pytest.mark.postgresql
@pytest.mark.parametrize('method,options', [('hnsw', {'m': 16, 'ef_construction': 64}),
                                            ('ivfflat', {'lists': 4})])
def test_vector_index_opclasses(database, method, options):
    previous_plan = None
    for opclass in ('vector_cosine_ops', 'vector_l2_ops'):
        desired = model('3', [{
            'columns': ['embedding'], 'method': method, 'with_options': options,
            'opclasses': {'embedding': opclass}, 'name': 'by_embedding',
        }])
        plan = plan_migration(database, desired)
        assert f'USING {method} ("embedding" "{opclass}")' in plan['sql']
        if previous_plan:
            with pytest.raises(StaleMigrationPlan):
                apply_migration(database, desired, expected_plan=previous_plan)
            assert plan['sql'].count('DROP INDEX') == 1
            assert any('vector_cosine_ops' in w and opclass in w for w in plan['warnings'])
        result = apply_migration(database, desired, expected_plan=plan['plan_id'])
        assert result['verified'], result['remaining']
        unchanged = plan_migration(database, desired)
        assert unchanged['empty']
        previous_plan = unchanged['plan_id']
        live = database.adapter.reader.get_json_struct(database.get_dbname(), schemas=['app'])
        indexes = live['root']['schemas']['app']['tables']['items']['indexes']
        (item,) = indexes.values()
        actual = item['attributes']
        if method == 'ivfflat' and opclass == 'vector_l2_ops':
            # pgvector declares L2 as the implicit IVFFlat class.
            assert 'opclasses' not in actual
            assert plan_migration(database, model('3', [{
                'columns': ['embedding'], 'method': method, 'with_options': options,
                'name': 'by_embedding',
            }]))['empty']
        else:
            assert actual['opclasses'] == {'embedding': opclass}
        assert actual['with_options'] == {k: str(v) for k, v in options.items()}
