"""Physical index names and ordering survive DDL and introspection (#8, #9)."""

from copy import deepcopy
from uuid import uuid4

import pytest

from asqueel_migration import JsonStructureProducer, SqliteDatabase, SqlMigrator
from asqueel_migration.writers import MssqlWriter, MysqlWriter, PgWriter, SqliteWriter

from .support.orm_producer import SrcModel
from .support.pg_database import PgTestDatabase


@pytest.mark.parametrize('writer_class', [PgWriter, MysqlWriter, MssqlWriter, SqliteWriter])
@pytest.mark.parametrize('name', ['select', 'ix-with-dash', 'MixedCase', 'ix"quoted',
                                  'ix`tick', 'ix]bracket', 'ix  spaced'])
def test_quoted_index_ddl(writer_class, name):
    writer = writer_class()
    quoted = '"' + name.replace('"', '""') + '"'
    assert writer.quote_identifier(name) == quoted
    target = f'"alfa".{quoted}' if writer_class is SqliteWriter else quoted
    table = '"invoice"' if writer_class is SqliteWriter else '"alfa"."invoice"'
    method = ' USING btree' if writer_class is PgWriter else ''
    assert writer.create_index_sql('alfa', 'invoice', {'title': None, 'id': 'DESC'},
                                   index_name=name) == (
        f'CREATE INDEX {target} ON {table}{method} ("title", "id" DESC);'
    )
    expected_drop = (f'DROP INDEX {quoted} ON "alfa"."invoice";'
                     if writer_class in (MysqlWriter, MssqlWriter)
                     else f'DROP INDEX IF EXISTS "alfa".{quoted};')
    assert writer.drop_index_sql('alfa', 'invoice', name) == expected_drop


@pytest.fixture(params=['sqlite', pytest.param('pg', marks=pytest.mark.postgresql)])
def index_db(request, tmp_path):
    if request.param == 'sqlite':
        db = SqliteDatabase({'dbname': str(tmp_path / 'index.sqlite')},
                            application_schemas=['alfa'])
    else:
        source = SrcModel()
        source.package('alfa')
        db = PgTestDatabase('test_indexes_' + uuid4().hex[:12],
                            request.getfixturevalue('pg_server'), source)
    yield db
    if request.param == 'pg':
        db.dropDb(db.get_dbname())
    else:
        db.closeConnection()


def model(db, name, order='DESC'):
    return JsonStructureProducer({'db': db.get_dbname(), 'schemas': [
        {'name': 'alfa', 'tables': [{'name': 'invoice', 'pkey': 'id', 'columns': [
            {'name': 'id', 'dtype': 'I'}, {'name': 'title', 'dtype': 'T'}],
            'indexes': [{'name': name, 'columns': {'title': None, 'id': order}}]}]}
    ]}).get_json_struct()


def migrator(db, structure, **kwargs):
    result = SqlMigrator(db, **kwargs)
    result.ormStructure = deepcopy(structure)
    result.prepareMigrationCommands()
    return result


@pytest.mark.parametrize('name', ['ix_recipe_title_id', 'select', 'MixedCase',
                                  'ix-with-dash', 'ix"quoted', 'ix  spaced'])
def test_name_order_and_rebuild_roundtrip(index_db, name):
    structure = model(index_db, name)
    (key,) = structure['root']['schemas']['alfa']['tables']['invoice']['indexes']
    first = migrator(index_db, structure)
    first.applyChanges()
    inspected = index_db.adapter.reader.get_json_struct(index_db.get_dbname(), schemas=['alfa'])
    index = inspected['root']['schemas']['alfa']['tables']['invoice']['indexes'][key]
    assert index['attributes']['index_name'] == name
    assert index['attributes']['columns'] == {'title': None, 'id': 'DESC'}
    assert migrator(index_db, structure).getChanges() == ''
    # Changing the ordering keeps the structural identity but replaces the index.
    changed = model(index_db, name, order=None)
    rebuild = migrator(index_db, changed)
    assert 'DROP INDEX' in rebuild.getChanges()
    rebuild.applyChanges()
    assert migrator(index_db, changed).getChanges() == ''
    # Explicit names are changed only when requested by the caller.
    renamed = model(index_db, 'new"name', order=None)
    assert migrator(index_db, renamed).getChanges() == ''
    migrator(index_db, renamed, ignore_constraint_name=False).applyChanges()
    assert migrator(index_db, renamed, ignore_constraint_name=False).getChanges() == ''


@pytest.mark.parametrize('ignore_name', [False, True])
def test_name_and_definition_change_together(index_db, ignore_name):
    migrator(index_db, model(index_db, 'old"name')).applyChanges()
    desired = model(index_db, 'new"name', order=None)
    change = migrator(index_db, desired, ignore_constraint_name=ignore_name)
    change.applyChanges()
    assert migrator(index_db, desired, ignore_constraint_name=ignore_name).getChanges() == ''
    inspected = index_db.adapter.reader.get_json_struct(index_db.get_dbname(), schemas=['alfa'])
    indexes = inspected['root']['schemas']['alfa']['tables']['invoice']['indexes']
    assert {index['attributes']['index_name'] for index in indexes.values()} == {
        'old"name' if ignore_name else 'new"name'
    }


def test_structural_name_is_the_fallback(tmp_path):
    db = SqliteDatabase({'dbname': str(tmp_path / 'unused.sqlite')})
    structure = model(db, 'authored')
    index = next(iter(structure['root']['schemas']['alfa']['tables']['invoice']['indexes'].values()))
    del index['attributes']['index_name']
    sql = SqlMigrator(db).createIndexSql(index)
    assert f'INDEX "alfa"."{index["entity_name"]}"' in sql


@pytest.mark.parametrize('descending', ['title', 'id'])
def test_descending_flag_at_each_ordinal(index_db, descending):
    structure = model(index_db, 'ix_order')
    index = next(iter(structure['root']['schemas']['alfa']['tables']['invoice']['indexes'].values()))
    index['attributes']['columns'] = {
        column: 'DESC' if column == descending else None for column in ['title', 'id']
    }
    migrator(index_db, structure).applyChanges()
    inspected = index_db.adapter.reader.get_json_struct(index_db.get_dbname(), schemas=['alfa'])
    recovered = inspected['root']['schemas']['alfa']['tables']['invoice']['indexes'][index['entity_name']]
    assert recovered['attributes']['columns'] == index['attributes']['columns']
    assert migrator(index_db, structure).getChanges() == ''


def opclass_model(opclasses):
    return JsonStructureProducer({'db': 'example', 'schemas': [
        {'name': 'alfa', 'tables': [{'name': 'invoice', 'columns': [
            {'name': 'id', 'dtype': 'I'}, {'name': 'title', 'dtype': 'T'},
            {'name': 'search', 'dtype': 'TSV'}],
            'indexes': [
                {'name': 'by_title', 'columns': {'title': None, 'id': 'DESC'},
                 'method': 'btree', 'opclasses': opclasses},
                {'columns': ['id']}, {'columns': ['search'], 'method': 'gin'},
            ]}]}
    ]}).get_json_struct()


def test_opclass_contract(index_db):
    from asqueel_migration import StructureValidator, XmlStructureProducer, struct_to_xml
    from asqueel_migration.exceptions import SqlMigrationError

    desired = opclass_model({'title': 'pg_catalog.text_pattern_ops'})
    assert StructureValidator().validate(desired) == desired
    assert XmlStructureProducer(struct_to_xml(desired)).get_json_struct() == desired
    if isinstance(index_db, SqliteDatabase):
        with pytest.raises(SqlMigrationError, match='opclasses'):
            migrator(index_db, desired)
        return
    first = migrator(index_db, desired)
    assert '("title" "pg_catalog"."text_pattern_ops", "id" DESC)' in first.getChanges()
    first.applyChanges()
    assert migrator(index_db, desired).getChanges() == ''
    assert migrator(index_db, opclass_model({'title': 'text_pattern_ops', 'id': 'int4_ops'})).getChanges() == ''
    assert 'DROP INDEX' in migrator(index_db, opclass_model({'title': 'other.text_pattern_ops'})).getChanges()
    rebuild = migrator(index_db, opclass_model({}))
    assert rebuild.getChanges().count('DROP INDEX') == 1
    rebuild.applyChanges()
    assert migrator(index_db, opclass_model({})).getChanges() == ''


@pytest.mark.parametrize('bad', [
    {'search': 'text_ops'}, {'title': 'x.y.z'}, {'title': 'x; DROP TABLE t'},
    {'title': 'x.'}, {'title': '"name"'}, {'title': ''}, {'title': None},
    {'title': 'x' * 64}, [], 'text_ops',
])
def test_invalid_opclasses(bad):
    from asqueel_migration import StructureValidator
    from asqueel_migration.exceptions import SqlValidationError

    with pytest.raises(ValueError, match='opclasses'):
        opclass_model(bad)
    with pytest.raises(ValueError, match='opclasses'):
        PgWriter().create_index_sql('alfa', 'invoice', ['title'], opclasses=bad)
    raw = opclass_model({})
    indexes = raw['root']['schemas']['alfa']['tables']['invoice']['indexes']
    next(iter(indexes.values()))['attributes']['opclasses'] = bad
    with pytest.raises(SqlValidationError, match='opclasses'):
        StructureValidator().validate(raw)


@pytest.mark.parametrize('backend', ['mysql', 'mssql', 'duckdb'])
def test_opclasses_rejected_before_connection(backend, tmp_path):
    from asqueel_migration import database_for, plan_migration
    from asqueel_migration.exceptions import SqlMigrationError

    db = database_for(backend, {'dbname': str(tmp_path / 'demo')}, application_schemas=['alfa'])
    with pytest.raises(SqlMigrationError, match='opclasses'):
        plan_migration(db, opclass_model({'title': 'text_pattern_ops'}))


def test_opclass_schema_and_sort_on_same_key(monkeypatch):
    from asqueel_migration.readers.pg_reader import PgReader

    reader = PgReader()
    rows = [('alfa', 'invoice', 'by_title', 'title', False, 1, 'btree', None, None,
             None, 0, None, False, 'Hidden', 'Pattern', False, False)]
    monkeypatch.setattr(reader, '_fetch', lambda *args: rows)
    attrs = reader.fetch_indexes(['alfa'])['alfa', 'invoice']['by_title']
    assert attrs['opclasses'] == {'title': 'Hidden.Pattern'}
    ddl = PgWriter().create_index_sql('alfa', 'invoice', attrs['columns'],
                                      index_name='by_title', opclasses=attrs['opclasses'])
    assert '("title" "Hidden"."Pattern" DESC)' in ddl


@pytest.mark.postgresql
def test_unique_opclass_survives_standalone_read(pg_server):
    source = SrcModel()
    source.package('alfa')
    db = PgTestDatabase('test_indexes_' + uuid4().hex[:12], pg_server, source)
    try:
        for opclasses in ({}, {'title': 'text_pattern_ops'}, {}):
            desired = JsonStructureProducer({'db': db.get_dbname(), 'schemas': [
                {'name': 'alfa', 'tables': [{'name': 'invoice', 'columns': [
                    {'name': 'title', 'dtype': 'T'}], 'indexes': [
                    {'name': 'by_title', 'columns': ['title'], 'unique': True,
                     'opclasses': opclasses}]}]}
            ]}).get_json_struct()
            migrator(db, desired).applyChanges()
            assert migrator(db, desired).getChanges() == ''
            if opclasses:
                live = db.adapter.reader.get_json_struct(db.get_dbname(), schemas=['alfa'])
                table = live['root']['schemas']['alfa']['tables']['invoice']
                assert len(table['indexes']) == 1
                index, = table['indexes'].values()
                assert index['attributes']['opclasses'] == opclasses
    finally:
        db.dropDb(db.get_dbname())
