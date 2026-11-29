"""DuckDB backend: catalog read, creation, additive changes, conversion loss rule, refusals."""

import pytest

from asqueel_migration import (
    JsonStructureProducer,
    apply_migration,
    database_for,
    plan_migration,
)

duckdb = pytest.importorskip('duckdb', minversion='2.0')
pytestmark = pytest.mark.duckdb


def model(happened='T', qty_index=True, loose_extra=(), line_relations=()):
    event = {'name': 'event', 'pkey': 'id', 'comment': 'events', 'columns': [
        {'name': 'id', 'dtype': 'L', 'notnull': True},
        {'name': 'name', 'dtype': 'A', 'size': ':40', 'unique': True},
        {'name': 'price', 'dtype': 'N', 'size': '10,2', 'comment': 'unit price'},
        {'name': 'happened', 'dtype': happened},
        {'name': 'day', 'dtype': 'D'},
        {'name': 'moment', 'dtype': 'DH'},
        {'name': 'stamp', 'dtype': 'DHZ'},
        {'name': 'active', 'dtype': 'B', 'sqldefault': 'true'},
        {'name': 'ratio', 'dtype': 'R'},
        {'name': 'payload', 'dtype': 'O'},
    ]}
    line = {'name': 'line', 'pkey': 'id', 'columns': [
        {'name': 'id', 'dtype': 'I', 'notnull': True},
        {'name': 'event_id', 'dtype': 'L'},
        {'name': 'other_id', 'dtype': 'I'},
        {'name': 'qty', 'dtype': 'N'},
    ], 'relations': [
        {'columns': ['event_id'], 'related_schema': 'alfa', 'related_table': 'event', 'related_columns': ['id']},
        *line_relations,
    ], 'indexes': [{'name': 'line_qty', 'columns': ['qty']}] if qty_index else []}
    loose = {'name': 'loose', 'pkey': 'id', 'columns': [
        {'name': 'id', 'dtype': 'I', 'notnull': True},
        {'name': 'value', 'dtype': 'T'},
        *loose_extra,
    ]}
    return JsonStructureProducer({'db': 'demo', 'schemas': [
        {'name': 'alfa', 'tables': [event, line, loose]},
    ]}).get_json_struct()


def loose_model(dtype, size=None):
    structure = model()
    attributes = structure['root']['schemas']['alfa']['tables']['loose']['columns']['value']['attributes']
    attributes['dtype'] = dtype
    if size:
        attributes['size'] = size
    return structure


@pytest.fixture
def db(tmp_path):
    database = database_for('duckdb', {'dbname': str(tmp_path / 'data' / 'demo.duckdb')},
                            application_schemas=['alfa'])
    try:
        yield database
    finally:
        database.closeConnection()


def migrate(db, structure, **options):
    plan = plan_migration(db, structure, **options)
    return apply_migration(db, structure, expected_plan=plan['plan_id'], **options)


def rows(db, sql):
    return db.execute(sql).fetchall()


def test_created_database_reads_back_without_differences(db):
    result = migrate(db, model())
    assert result['verified']
    assert plan_migration(db, model())['empty']
    assert rows(db, "SELECT comment FROM duckdb_columns() WHERE table_name = 'event' "
                    "AND column_name = 'price'") == [('unit price',)]
    assert rows(db, "SELECT constraint_type FROM duckdb_constraints() WHERE table_name = 'line' "
                    "AND constraint_type = 'FOREIGN KEY'") == [('FOREIGN KEY',)]
    assert rows(db, "SELECT index_name FROM duckdb_indexes() WHERE table_name = 'line'") == [('line_qty',)]


def test_additive_changes_on_a_populated_table(db):
    migrate(db, model())
    db.adapter.execute("INSERT INTO alfa.loose VALUES (1, 'a')")
    structure = model(loose_extra=[{'name': 'note', 'dtype': 'T'},
                                   {'name': 'flag', 'dtype': 'I', 'notnull': True, 'sqldefault': '7'}])
    result = migrate(db, structure)
    assert result['verified']
    assert rows(db, 'SELECT id, value, note, flag FROM alfa.loose') == [(1, 'a', None, 7)]


def test_text_sizes_are_not_compared(db):
    migrate(db, model())
    assert plan_migration(db, loose_model('A', ':3'))['empty']
    assert plan_migration(db, loose_model('C', '5'))['empty']


@pytest.mark.parametrize('options', [{}, {'force': True}, {'backup': True}])
def test_exact_conversion_runs_in_every_mode(db, options):
    migrate(db, model())
    db.adapter.execute("INSERT INTO alfa.loose VALUES (1, '42'), (2, NULL)")
    result = migrate(db, loose_model('I'), **options)
    assert result['verified'] and result['backups'] == {}
    assert rows(db, 'SELECT value FROM alfa.loose ORDER BY id') == [(42,), (None,)]


@pytest.mark.parametrize('value', ["'0042'", "'abc'"])
def test_lost_value_blocks_by_default(db, value):
    migrate(db, model())
    db.adapter.execute(f'INSERT INTO alfa.loose VALUES (1, {value})')
    plan = plan_migration(db, loose_model('I'))
    assert [change['capability'] for change in plan['skipped_changes']] == ['lossless_column_conversion']
    assert plan['sql'] == ''


def test_force_sets_lost_values_to_null(db):
    migrate(db, model())
    db.adapter.execute("INSERT INTO alfa.loose VALUES (1, '0042'), (2, '42'), (3, 'abc')")
    result = migrate(db, loose_model('I'), force=True)
    assert result['verified'] and result['backups'] == {}
    assert rows(db, 'SELECT value FROM alfa.loose ORDER BY id') == [(None,), (42,), (None,)]


def test_backup_keeps_originals_in_bck_and_survives_removals(db):
    migrate(db, model())
    db.adapter.execute("INSERT INTO alfa.loose VALUES (1, '0042'), (2, '42')")
    result = migrate(db, loose_model('I'), backup=True, allow_removals=True)
    assert result['verified']
    assert result['backups']['alfa.loose.value']['lost_values'] == 1
    assert rows(db, 'SELECT value, value_bck FROM alfa.loose ORDER BY id') == [(None, '0042'), (42, '42')]
    assert rows(db, "SELECT data_type, comment FROM duckdb_columns() WHERE column_name = 'value_bck'") == [
        ('VARCHAR', 'asqueel:conversion-backup')]
    assert plan_migration(db, loose_model('I'), allow_removals=True)['empty']


def test_numeric_scale_reduction_follows_the_loss_rule(db):
    migrate(db, loose_model('N', '10,2'))
    db.adapter.execute('INSERT INTO alfa.loose VALUES (1, 42.50), (2, 42.00)')
    assert plan_migration(db, loose_model('N', '10,0'))['skipped']
    result = migrate(db, loose_model('N', '10,0'), force=True)
    assert result['verified']
    assert [row[0] for row in rows(db, 'SELECT value FROM alfa.loose ORDER BY id')] == [None, 42]


@pytest.mark.parametrize(('table', 'column', 'dtype', 'reason'), [
    ('line', 'qty', 'I', 'the table has an index'),
    ('event', 'name', 'I', 'PRIMARY KEY or UNIQUE'),
    ('event', 'happened', 'I', 'a foreign key references the table'),
])
def test_unsupported_type_changes_are_skipped(db, table, column, dtype, reason):
    migrate(db, model())
    structure = model()
    structure['root']['schemas']['alfa']['tables'][table]['columns'][column]['attributes']['dtype'] = dtype
    plan = plan_migration(db, structure, force=True)
    assert [change['capability'] for change in plan['skipped_changes']] == ['alter_column_type']
    assert reason in plan['skipped'][0]


def test_foreign_key_on_an_existing_table_is_skipped(db):
    migrate(db, model())
    structure = model(line_relations=[{'columns': ['other_id'], 'related_schema': 'alfa',
                                       'related_table': 'loose', 'related_columns': ['id']}])
    plan = plan_migration(db, structure)
    assert plan['skipped']


def test_failed_ddl_rolls_back_the_whole_unit(db):
    migrate(db, model())
    with pytest.raises(duckdb.Error, match='stop'):
        db.adapter.execute("ALTER TABLE alfa.loose ADD COLUMN note VARCHAR; SELECT error('stop');")
    assert plan_migration(db, model())['empty']
    assert rows(db, "SELECT count(*) FROM duckdb_columns() WHERE column_name = 'note'") == [(0,)]


def serial_model(extra=()):
    structure = model(loose_extra=extra)
    structure['root']['schemas']['alfa']['tables']['loose']['columns']['id']['attributes']['dtype'] = 'serial'
    return structure


def sequences(db):
    return rows(db, 'SELECT schema_name, sequence_name FROM duckdb_sequences() ORDER BY sequence_name')


def test_serial_key_uses_a_sequence_and_reads_back(db):
    result = migrate(db, serial_model())
    assert result['verified']
    assert sequences(db) == [('alfa', 'loose_id_seq')]
    db.adapter.execute("INSERT INTO alfa.loose (value) VALUES ('a'), ('b')")
    assert rows(db, 'SELECT id, value FROM alfa.loose ORDER BY id') == [(1, 'a'), (2, 'b')]
    assert plan_migration(db, serial_model())['empty']


def test_serial_column_added_and_removed_with_its_sequence(db):
    migrate(db, model())
    db.adapter.execute("INSERT INTO alfa.loose VALUES (1, 'a'), (2, 'b')")
    structure = model(loose_extra=[{'name': 'counter', 'dtype': 'serial'}])
    plan = plan_migration(db, structure)
    assert plan['sql'].index('CREATE SEQUENCE') < plan['sql'].index('ADD COLUMN')
    assert migrate(db, structure)['verified']
    assert sequences(db) == [('alfa', 'loose_counter_seq')]
    assert rows(db, 'SELECT id, counter FROM alfa.loose ORDER BY id') == [(1, 1), (2, 2)]
    assert plan_migration(db, structure)['empty']
    plan = plan_migration(db, model(), allow_removals=True)
    assert plan['sql'].index('DROP COLUMN') < plan['sql'].index('DROP SEQUENCE')
    assert migrate(db, model(), allow_removals=True)['verified']
    assert sequences(db) == []
    assert plan_migration(db, model(), allow_removals=True)['empty']


def test_nextval_default_with_another_sequence_stays_a_default(db):
    migrate(db, model())
    db.adapter.execute('CREATE SEQUENCE alfa.shared_seq; '
                       "ALTER TABLE alfa.loose ADD COLUMN counter BIGINT DEFAULT nextval('alfa.shared_seq')")
    reader = db.adapter.reader
    reader.connect()
    try:
        columns = reader.fetch_base_structure(['alfa'])
    finally:
        reader.close()
    counter = next(col for col in columns if col['name'] == 'counter')
    assert (counter['dtype'], counter['sqldefault']) == ('L', "nextval('alfa.shared_seq')")
