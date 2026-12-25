"""Wheel integration checks on two disposable PostgreSQL services in release CI."""
import os
from contextlib import closing, contextmanager
from uuid import uuid4

import psycopg
import pytest
from asqueel import AsqueelDb, MigrationError, SqlDatabaseConfig
from psycopg.conninfo import make_conninfo


@contextmanager
def fresh_database(port=5432, *, limited=False):
    name = 'vec_' + uuid4().hex
    params = {'host': '127.0.0.1', 'port': port, 'user': 'postgres',
              'password': os.environ['GNR_TEST_PG_PASSWORD']}
    with psycopg.connect(**params, dbname='postgres', autocommit=True) as admin:
        if limited:
            admin.execute(f"CREATE ROLE {name} LOGIN PASSWORD 'temporary'")
            params.update(user=name, password='temporary')
        admin.execute(f"CREATE DATABASE {name} OWNER {params['user']} TEMPLATE template0")
        try:
            dsn = make_conninfo(**params, dbname=name)
            with psycopg.connect(dsn, autocommit=True) as conn:
                assert not conn.execute("SELECT 1 FROM pg_extension WHERE extname='vector'").fetchone()
                yield conn, dsn
        finally:
            admin.execute(f'DROP DATABASE {name} WITH (FORCE)')
            if limited:
                admin.execute(f'DROP ROLE {name}')


def model(dsn, kind, size='3'):
    config = SqlDatabaseConfig()
    root = config.source.db('check', implementation='postgres', conninfo=dsn)
    package = root.packages().package('app', sqlschema='app', sqlprefix=False)
    table = package.tables().table('doc', pkey='id')
    table.column('id', dtype='L')
    if kind in ('body', 'option'):
        table.column('body', dtype='T')
    if kind == 'option':
        root.options().embeddingProfile('text', model='test', dimensions=3)
        table.options().embedding('body')
    if kind == 'direct':
        table.column('embedding', dtype='VEC', **({'size': size} if size else {}))
    return closing(AsqueelDb(config))


@pytest.mark.parametrize('kind,size,initial', [
    ('direct', '3', None), ('direct', None, None),
    ('direct', '3', 'id'), ('direct', None, 'id'),
    ('option', '3', None), ('option', '3', 'body'), ('option', '3', 'id'),
])
def test_wheel_vector(kind, size, initial):
    with fresh_database() as (conn, dsn):
        if initial:
            with model(dsn, initial) as first:
                assert 'EXTENSION' not in first.migration_plan()['sql']
                first.migrate()
        with model(dsn, kind, size) as db:
            sql = db.migration_plan()['sql']
            assert sql.count('CREATE EXTENSION') == 1
            assert sql.index('CREATE EXTENSION IF NOT EXISTS "vector"') < sql.index(
                'ADD COLUMN' if initial else 'CREATE TABLE')
            assert db.migrate()['verified']
            assert db.migration_plan()['empty']
            field = 'body_emb' if kind == 'option' else 'embedding'
            actual = conn.execute(
                "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                "WHERE attrelid='app.doc'::regclass AND attname=%s", (field,)
            ).fetchone()
            assert actual == ('vector(3)' if size else 'vector',)
            insert = f'INSERT INTO app.doc(id,{field}) VALUES (%s,%s) RETURNING vector_dims({field})'
            assert conn.execute(insert, (1, '[1,2,3]')).fetchone() == (3,)
            if size:
                with pytest.raises(psycopg.Error, match='expected 3 dimensions'):
                    conn.execute(insert, (2, '[1,2]'))
            else:
                assert conn.execute(insert, (2, '[1,2]')).fetchone() == (2,)


@pytest.mark.parametrize('port,limited,message', [
    (5432, True, 'permission denied to create extension "vector"'),
    (5433, False, 'extension "vector" is not available'),
])
def test_activation_failure(port, limited, message):
    with fresh_database(port, limited=limited) as (conn, dsn), model(dsn, 'direct') as db:
        with pytest.raises(MigrationError, match=message):
            db.migrate()
        assert not conn.execute("SELECT 1 FROM pg_extension WHERE extname='vector'").fetchone()
        assert conn.execute("SELECT to_regclass('app.doc')").fetchone() == (None,)
