"""Structural previews, grouped loss analysis and the locked PostgreSQL execution path."""
from uuid import uuid4

import pytest

from asqueel_migration import (
    JsonStructureProducer,
    MigrationExecutionError,
    StaleMigrationPlan,
    UnsupportedMigration,
    apply_migration,
    database_for,
    migrate,
    migration_plan,
    plan_migration,
)
from asqueel_migration.conversion_checks import ConversionChecks


def model(dtype='T', tables=('items',)):
    return JsonStructureProducer({'db': 'example', 'schemas': [{'name': 'app', 'tables': [
        {'name': name, 'columns': [{'name': field, 'dtype': dtype} for field in ('a', 'b')]}
        for name in tables
    ]}]}).get_json_struct()


@pytest.fixture
def pg(pg_server):
    import psycopg
    from psycopg import sql

    name = 'test_checks_' + uuid4().hex[:12]
    db = database_for('postgres', dict(pg_server, dbname=name), application_schemas=['app'])
    try:
        db.migrate(model())
        yield db
    finally:
        db.closeConnection()
        with psycopg.connect(**pg_server, dbname='postgres', autocommit=True) as conn:
            conn.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))


def test_sqlite_analysis_and_deprecation(tmp_path):
    db = database_for('sqlite', {'dbname': str(tmp_path / 'demo.db')}, application_schemas=['app'])
    try:
        db.migrate(model())
        db.adapter.execute("INSERT INTO app.items VALUES ('001', '5'), ('x', NULL)")
        target = model('I')
        structural = db.migrationPlan(target)
        assert not structural['skipped'] and 'rows' not in structural['conversions']['app.items']
        analysis = migration_plan(db, target, analyze=True)
        assert analysis['plan_id'] == structural['plan_id']
        assert analysis['conversions']['app.items']['columns']['a']['incompatible'] == 2
        with pytest.raises(UnsupportedMigration):
            db.migrate(target, expected_plan=structural)
        with pytest.warns(DeprecationWarning, match='plan_migration'):
            old = plan_migration(db, target, backup=True)
        with pytest.warns(DeprecationWarning, match='apply_migration'):
            result = apply_migration(db, target, expected_plan=old['plan_id'], backup=True)
        assert result['verified'] and result['plan_id'] == old['plan_id']
        assert result['backups']['app.items.a']['lost_values'] == 2
    finally:
        db.closeConnection()


@pytest.mark.postgresql
def test_grouped_analysis_and_review(pg, monkeypatch):
    import psycopg

    pg.adapter.execute("INSERT INTO app.items VALUES ('0042','1'), ('bad',NULL), ('5','7')")
    scans = []
    orig = psycopg.Cursor.execute

    def trace(cursor, query, *args, **kwargs):
        if isinstance(query, str) and 'FROM "app"."items"' in query and query.startswith('SELECT'):
            scans.append(query)
        return orig(cursor, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, 'execute', trace)
    target = model('I')
    plan = pg.migrationPlan(target, backup=True)
    assert not scans and not plan['empty']
    analysis = pg.migrationPlan(target, analyze=True, backup=True)
    assert len(scans) == 1 and scans[0].count('count(CASE') == 2
    assert plan['plan_id'] == analysis['plan_id']
    table = analysis['conversions']['app.items']
    assert table['rows'] == 3 and table['columns']['b']['nulls'] == 1
    assert table['columns']['a']['incompatible'] == 2
    pg.adapter.execute("UPDATE app.items SET a='6' WHERE a='bad'")
    with pytest.raises(StaleMigrationPlan):
        pg.migrate(target, backup=True, expected_plan=analysis)
    assert pg.migrationPlan(model())['empty']
    scans.clear()
    result = pg.migrate(target, backup=True, expected_plan=plan)
    assert len(scans) == 1 and result['verified']
    assert result['backups']['app.items.a']['lost_values'] == 1
    assert pg.execute('SELECT a_bck FROM app.items WHERE a IS NULL').fetchone() == ('0042',)


@pytest.mark.postgresql
@pytest.mark.parametrize('reviewed', [False, True])
def test_concurrent_writer_between_check_and_ddl(pg, monkeypatch, reviewed):
    import psycopg

    pg.adapter.execute("INSERT INTO app.items VALUES ('1','2'); CREATE TABLE app.other(n int)")
    target = model('I')
    plan = pg.migrationPlan(target) if reviewed else None
    measure = ConversionChecks.measure
    attempts = []

    def after_scan(checks, execute, quote):
        measure(checks, execute, quote)
        with pg.adapter.connect(autocommit=True) as other:
            other.execute("SET lock_timeout='250ms'")
            other.execute('INSERT INTO app.other VALUES (1)')
            for value in ('0042', 'bad'):
                with pytest.raises(psycopg.errors.LockNotAvailable):
                    other.execute('INSERT INTO app.items VALUES (%s, NULL)', (value,))
                attempts.append(value)

    monkeypatch.setattr(ConversionChecks, 'measure', after_scan)
    assert migrate(pg, target, expected_plan=plan)['verified']
    assert attempts == ['0042', 'bad']
    with pg.adapter.connect(autocommit=True) as other:
        assert other.execute('SELECT * FROM app.items').fetchall() == [(1, 2)]
        assert other.execute('SELECT * FROM app.other').fetchall() == [(1,)]
        other.execute("SET lock_timeout='250ms'")
        other.execute('INSERT INTO app.items VALUES (3,4)')


@pytest.mark.postgresql
def test_early_write_and_rollback(pg):
    target = model('I')
    plan = pg.migrationPlan(target)
    pg.adapter.execute("INSERT INTO app.items VALUES ('0042', NULL)")
    with pytest.raises(UnsupportedMigration):
        pg.migrate(target, expected_plan=plan)
    with pg.adapter.connect(autocommit=True) as conn:
        conn.execute("SET lock_timeout='250ms'")
        assert conn.execute('SELECT a FROM app.items').fetchone() == ('0042',)
        conn.execute("UPDATE app.items SET a='1'")
    target['root']['schemas']['app']['tables']['items']['columns']['b']['attributes']['notnull'] = True
    with pytest.raises(MigrationExecutionError) as error:
        pg.migrate(target)
    assert error.value.rolled_back
    assert pg.migrationPlan(model())['empty']


@pytest.mark.postgresql
def test_empty_tables_lock_order_and_no_locks_on_additions(pg, monkeypatch):
    import psycopg

    locks = []
    orig = psycopg.Cursor.execute

    def trace(cursor, query, *args, **kwargs):
        if isinstance(query, str) and query.startswith('LOCK TABLE'):
            locks.append(query)
        return orig(cursor, query, *args, **kwargs)

    monkeypatch.setattr(psycopg.Cursor, 'execute', trace)
    tables = ('items', 'another')
    pg.migrate(model(tables=tables))
    assert not locks
    result = pg.migrate(model('I', tables))
    assert locks == [f'LOCK TABLE "app"."{t}" IN ACCESS EXCLUSIVE MODE' for t in sorted(tables)]
    assert result['verified'] and not result['backups']
    assert all(t['rows'] == 0 for t in result['conversions'].values())


@pytest.mark.postgresql
def test_low_level_zero_loss_plan_rechecks_late_writes(pg):
    from asqueel_migration import SqlMigrator

    pg.adapter.execute("INSERT INTO app.items VALUES ('42', '1')")
    job = SqlMigrator(pg, structure=model('I'))
    job.prepareMigrationCommands()
    pg.adapter.execute("UPDATE app.items SET a='0042'")
    with pytest.raises(MigrationExecutionError, match='lost value count changed') as error:
        job.applyChanges()
    assert error.value.rolled_back
    assert pg.execute('SELECT a FROM app.items').fetchone() == ('0042',)


def test_analysis_does_not_commit_borrowed_sqlite_transaction():
    import sqlite3

    from asqueel_migration.exceptions import SqlMigrationError

    conn = sqlite3.connect(':memory:')
    try:
        conn.execute("ATTACH ':memory:' AS app")
        db = database_for('sqlite', {'dbname': ':memory:'}, application_schemas=['app'], connection=conn)
        db.migrate(model())
        conn.execute("INSERT INTO app.items VALUES ('1','2')")
        assert db.migrationPlan(model('I'), analyze=True)['conversions']['app.items']['rows'] == 1
        assert conn.in_transaction
        with pytest.raises(SqlMigrationError, match='Commit or rollback'):
            db.migrate(model('I'))
        conn.rollback()
        assert conn.execute('SELECT count(*) FROM app.items').fetchone() == (0,)
    finally:
        conn.close()
