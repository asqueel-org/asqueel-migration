"""Service options (force, backup, ignore_constraint_name), backup report and facade factory."""

from uuid import uuid4

import pytest

from asqueel_migration import (
    JsonStructureProducer,
    MssqlDatabase,
    MysqlDatabase,
    PgDatabase,
    SqliteDatabase,
    UnsupportedMigration,
    apply_migration,
    database_for,
    plan_migration,
)
from asqueel_migration.exceptions import SqlMigrationError


@pytest.mark.parametrize(('implementation', 'facade'), [
    ('postgres', PgDatabase), ('postgres3', PgDatabase), ('postgres3:custom.module', PgDatabase),
    ('sqlite', SqliteDatabase), ('mysql', MysqlDatabase), ('mssql', MssqlDatabase),
])
def test_database_for_implementation(implementation, facade):
    db = database_for(implementation, {'dbname': 'target'}, application_schemas=['alfa'],
                      read_only_schemas=['ro'], tenant_schemas=['t1'])
    assert type(db) is facade
    assert db.get_dbname() == 'target'
    assert (db.getApplicationSchemas(), db.readOnlySchemas(), db.getTenantSchemas()) == (['alfa'], ['ro'], ['t1'])


def test_database_for_refusals():
    with pytest.raises(SqlMigrationError, match='Unsupported migration backend: oracle'):
        database_for('oracle', {'dbname': 'target'})
    with pytest.raises(SqlMigrationError, match='Only SQLite'):
        database_for('postgres', {'dbname': 'target'}, connection=object())


def model(dtype, indexed=False):
    table = {'name': 'event', 'pkey': 'id', 'columns': [
        {'name': 'id', 'dtype': 'I', 'notnull': True}, {'name': 'happened', 'dtype': dtype},
    ]}
    if indexed:
        table['indexes'] = [{'name': 'event_happened', 'columns': ['happened']}]
    return JsonStructureProducer({'db': 'demo', 'schemas': [{
        'name': 'alfa', 'tables': [table],
    }]}).get_json_struct()


@pytest.fixture
def pg_database(pg_server):
    import psycopg
    from psycopg import sql

    name = 'test_service_options_' + uuid4().hex[:12]
    db = database_for('postgres', dict(pg_server, dbname=name), application_schemas=['alfa'])
    try:
        yield db
    finally:
        db.closeConnection()
        with psycopg.connect(**pg_server, dbname='postgres', autocommit=True) as connection:
            connection.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))


def migrate(db, structure, **options):
    plan = plan_migration(db, structure, **options)
    return apply_migration(db, structure, expected_plan=plan['plan_id'], **options)


def filled(db):
    migrate(db, model('T'))
    db.adapter.execute("INSERT INTO alfa.event (id, happened) VALUES (1, '2026-01-02'), (2, 'not a date')")


@pytest.mark.postgresql
def test_filled_conversion_requires_force(pg_database):
    filled(pg_database)
    with pytest.raises(SqlMigrationError):
        plan_migration(pg_database, model('DH'))
    forced = plan_migration(pg_database, model('DH'), force=True)
    assert forced['plan_id'] != plan_migration(pg_database, model('DH'), backup=True)['plan_id']
    result = apply_migration(pg_database, model('DH'), expected_plan=forced['plan_id'], force=True)
    assert result['verified'] and result['backups'] == {}
    rows = pg_database.execute('SELECT id, happened::date::text FROM alfa.event ORDER BY id').fetchall()
    assert rows == [(1, '2026-01-02'), (2, None)]


@pytest.mark.postgresql
@pytest.mark.parametrize('allow_removals', [False, True])
def test_backup_report_keeps_lost_values(pg_database, allow_removals):
    filled(pg_database)
    result = migrate(pg_database, model('DH'), backup=True, allow_removals=allow_removals)
    report = result['backups']['alfa.event.happened']
    assert report['lost_values'] == 1
    # The comparison after apply runs without removals: it would drop the backup column.
    assert result['verified'], result['remaining']
    backup = report['backup_column']
    assert pg_database.execute(f'SELECT "{backup}" FROM alfa.event WHERE id = 2').fetchone() == ('not a date',)
    pg_database.commit()


@pytest.mark.postgresql
def test_backup_report_is_empty_without_loss(pg_database):
    migrate(pg_database, model('T'))
    pg_database.adapter.execute("INSERT INTO alfa.event (id, happened) VALUES (1, '2026-01-02')")
    result = migrate(pg_database, model('DH'), backup=True)
    assert result['backups'] == {} and result['verified']


@pytest.mark.postgresql
def test_ignore_constraint_name(pg_database):
    migrate(pg_database, model('T', indexed=True))
    pg_database.adapter.execute('ALTER INDEX alfa.event_happened RENAME TO manual_name')
    assert plan_migration(pg_database, model('T', indexed=True))['empty']
    plan = plan_migration(pg_database, model('T', indexed=True), ignore_constraint_name=False)
    assert 'manual_name' in plan['sql'] and 'event_happened' in plan['sql']
    apply_migration(pg_database, model('T', indexed=True), expected_plan=plan['plan_id'],
                    ignore_constraint_name=False)
    names = pg_database.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'alfa' "
                                "AND indexname NOT LIKE '%pkey'").fetchall()
    assert names == [('event_happened',)]
    pg_database.commit()


@pytest.fixture
def sqlite_database(tmp_path):
    db = database_for('sqlite', {'dbname': str(tmp_path / 'demo.db')}, application_schemas=['alfa'])
    try:
        yield db
    finally:
        db.closeConnection()


@pytest.mark.parametrize('options', [{}, {'force': True}, {'backup': True}])
def test_sqlite_refuses_a_dtype_change_whatever_the_options(sqlite_database, options):
    filled(sqlite_database)
    plan = plan_migration(sqlite_database, model('DH'), **options)
    assert [change['capability'] for change in plan['skipped_changes']] == ['alter_column_type']
    with pytest.raises(UnsupportedMigration, match='alter_column_type'):
        apply_migration(sqlite_database, model('DH'), expected_plan=plan['plan_id'], **options)


def test_sqlite_ignore_constraint_name(sqlite_database):
    migrate(sqlite_database, model('T', indexed=True))
    # SQLite has no ALTER INDEX ... RENAME: the index is recreated under another name.
    sqlite_database.adapter.execute('DROP INDEX alfa.event_happened; '
                                    'CREATE INDEX alfa.manual_name ON event (happened)')
    assert plan_migration(sqlite_database, model('T', indexed=True))['empty']
    plan = plan_migration(sqlite_database, model('T', indexed=True), ignore_constraint_name=False)
    assert 'manual_name' in plan['sql'] and 'event_happened' in plan['sql']
    apply_migration(sqlite_database, model('T', indexed=True), expected_plan=plan['plan_id'],
                    ignore_constraint_name=False)
    names = sqlite_database.execute("SELECT name FROM alfa.sqlite_master WHERE type = 'index' "
                                    "AND name NOT LIKE 'sqlite_autoindex%'").fetchall()
    assert names == [('event_happened',)]


def test_lossless_rebuild_preserves_catalog_data_and_autoincrement(sqlite_database):
    db = sqlite_database
    db.adapter.execute("""
        CREATE TABLE alfa.event (
            id integer PRIMARY KEY AUTOINCREMENT,
            happened text,
            payload blob DEFAULT X'01'
        );
        CREATE INDEX alfa.event_happened ON event(happened);
        CREATE TABLE alfa.audit (msg text);
        CREATE TRIGGER alfa.observe AFTER INSERT ON event BEGIN
            INSERT INTO audit VALUES ('insert;a');
            INSERT INTO audit VALUES ('insert;b');
        END;
        INSERT INTO alfa.event(id,happened,payload) VALUES (2,'42',X'0001'),(95,'3',NULL);
        DELETE FROM alfa.event WHERE id=95;
    """)
    result = migrate(db, model('I', indexed=True))
    assert result['verified']
    assert db.execute('SELECT id, happened, payload FROM alfa.event').fetchall() == [(2, 42, b'\x00\x01')]
    assert db.execute("SELECT seq FROM alfa.sqlite_sequence WHERE name='event'").fetchone() == (95,)
    assert db.execute('SELECT count(*) FROM alfa.audit').fetchone() == (4,)
    db.adapter.execute('INSERT INTO alfa.event(happened) VALUES (77)')
    assert db.execute('SELECT max(id) FROM alfa.event').fetchone() == (96,)
    assert db.execute('SELECT count(*) FROM alfa.audit').fetchone() == (6,)


def test_loss_introduced_after_planning_rolls_back_the_actual_rebuild(sqlite_database):
    from asqueel_migration import MigrationExecutionError, SqlMigrator

    db = sqlite_database
    migrate(db, model('T'))
    db.adapter.execute("INSERT INTO alfa.event(id,happened) VALUES (1,'12')")
    migrator = SqlMigrator(db, structure=model('I'))
    migrator.prepareMigrationCommands()
    assert 'DROP TABLE' in migrator.getChanges()
    db.adapter.execute("UPDATE alfa.event SET happened='012'")
    with pytest.raises(MigrationExecutionError) as error:
        migrator.applyChanges()
    assert error.value.rolled_back
    assert plan_migration(db, model('T'))['empty']
    assert db.execute('SELECT happened, typeof(happened) FROM alfa.event').fetchone() == ('012','text')


def test_sqlite_backup_report_and_removal_protection(sqlite_database):
    db = sqlite_database
    migrate(db, model('T'))
    db.adapter.execute("INSERT INTO alfa.event(id,happened) VALUES (1,'0042'), (2,'42')")
    desired = model('I')
    result = migrate(db, desired, backup=True, allow_removals=True)
    assert result['verified']
    report = result['backups']['alfa.event.happened']
    assert (report['lost_values'], report['backup_column']) == (1, 'happened_bck')
    assert plan_migration(db, desired, allow_removals=True)['empty']
    assert db.execute('SELECT happened,happened_bck FROM alfa.event ORDER BY id').fetchall() == [
        (None, '0042'), (42, '42')]


def test_sqlite_backup_rolls_back_if_loss_count_changes(sqlite_database):
    from asqueel_migration import MigrationExecutionError, SqlMigrator

    db = sqlite_database
    migrate(db, model('T'))
    db.adapter.execute("INSERT INTO alfa.event(id,happened) VALUES(1,'001'),(2,'2')")
    migrator = SqlMigrator(db, structure=model('I'), backup=True)
    migrator.prepareMigrationCommands()
    db.adapter.execute("UPDATE alfa.event SET happened='002' WHERE id=2")
    with pytest.raises(MigrationExecutionError) as exc:
        migrator.applyChanges()
    assert exc.value.rolled_back
    assert plan_migration(db, model('T'))['empty']
    assert [c[1] for c in db.execute('PRAGMA alfa.table_xinfo(event)')] == ['id', 'happened']
    assert db.execute('SELECT happened FROM alfa.event ORDER BY id').fetchall() == [('001',), ('002',)]


def test_sqlite_lossy_conversion_blocks_without_force_or_backup(sqlite_database):
    db = sqlite_database
    migrate(db, model('T'))
    db.adapter.execute("INSERT INTO alfa.event(id,happened) VALUES (1,'0042'), (2,'42')")
    plan = plan_migration(db, model('I'))
    assert [change['capability'] for change in plan['skipped_changes']] == ['lossless_column_conversion']
    assert 'conversion would lose values' in plan['skipped'][0]


def test_sqlite_force_sets_lost_values_to_null_without_backup(sqlite_database):
    db = sqlite_database
    migrate(db, model('T'))
    db.adapter.execute("INSERT INTO alfa.event(id,happened) VALUES (1,'0042'), (2,'42'), (3,NULL)")
    result = migrate(db, model('I'), force=True)
    assert result['verified'] and not result['backups']
    assert [c[1] for c in db.execute('PRAGMA alfa.table_xinfo(event)')] == ['id', 'happened']
    assert db.execute('SELECT happened, typeof(happened) FROM alfa.event ORDER BY id').fetchall() == [
        (None, 'null'), (42, 'integer'), (None, 'null')]


def test_sqlite_force_blocks_lost_values_on_not_null_column(sqlite_database):
    db = sqlite_database
    migrate(db, model('T'))
    db.adapter.execute("INSERT INTO alfa.event(id,happened) VALUES (1,'0042')")
    db.adapter.execute('ALTER TABLE alfa.event RENAME TO event_old')
    db.adapter.execute('CREATE TABLE alfa.event (id integer PRIMARY KEY, happened text NOT NULL)')
    db.adapter.execute('INSERT INTO alfa.event SELECT * FROM alfa.event_old')
    db.adapter.execute('DROP TABLE alfa.event_old')
    desired = model('I')
    desired['root']['schemas']['alfa']['tables']['event']['columns']['happened']['attributes']['notnull'] = True
    plan = plan_migration(db, desired, force=True)
    assert any('NOT NULL prevents replacing incompatible values' in warning for warning in plan['skipped'])
