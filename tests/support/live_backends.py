"""One fixture for the same scenario on the five backends.

``backend_db`` yields a database facade with the application schema
``alfa``. SQLite and DuckDB run in-process. PostgreSQL uses ``pg_server``.
MySQL and SQL Server start one Docker container each for the session.
"""

from uuid import uuid4

import pytest

from asqueel_migration import database_for

BACKENDS = [
    pytest.param('sqlite', marks=pytest.mark.sqlite),
    pytest.param('duckdb', marks=pytest.mark.duckdb),
    pytest.param('postgres', marks=pytest.mark.postgresql),
    pytest.param('mysql', marks=pytest.mark.mysql),
    pytest.param('mssql', marks=pytest.mark.mssql),
]


@pytest.fixture(scope='session')
def mysql_container():
    from .mysql_database import start_mysql_container, stop_mysql_container

    pytest.importorskip('pymysql')
    conf, container_id = start_mysql_container()
    yield conf
    stop_mysql_container(container_id)


@pytest.fixture(scope='session')
def mssql_container():
    from .mssql_database import MssqlContainer

    pytest.importorskip('pymssql')
    container = MssqlContainer()
    if not container.docker_available():
        pytest.skip('Docker is not available for SQL Server')
    container.start()
    try:
        yield container.conf()
    finally:
        container.stop()


@pytest.fixture(params=BACKENDS)
def backend_db(request, tmp_path):
    backend = request.param
    name = 'test_live_' + uuid4().hex[:10]
    if backend == 'sqlite':
        db = database_for('sqlite', {'dbname': str(tmp_path / 'data' / 'demo.sqlite')},
                          application_schemas=['alfa'])
        yield db
        db.closeConnection()
    elif backend == 'duckdb':
        pytest.importorskip('duckdb', minversion='2.0')
        db = database_for('duckdb', {'dbname': str(tmp_path / 'data' / 'demo.duckdb')},
                          application_schemas=['alfa'])
        yield db
        db.closeConnection()
    elif backend == 'postgres':
        import psycopg
        from psycopg import sql

        server = request.getfixturevalue('pg_server')
        db = database_for('postgres', dict(server, dbname=name), application_schemas=['alfa'])
        yield db
        db.closeConnection()
        with psycopg.connect(**server, dbname='postgres', autocommit=True) as connection:
            connection.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))
    elif backend == 'mysql':
        conf = request.getfixturevalue('mysql_container')
        # MySQL schemas are databases: "alfa" is a database beside the application one.
        db = database_for('mysql', dict(conf, dbname=name), application_schemas=['alfa'])
        drop = ('SET FOREIGN_KEY_CHECKS = 0;\nDROP DATABASE IF EXISTS "alfa";\n'
                f'DROP DATABASE IF EXISTS "{name}";\nSET FOREIGN_KEY_CHECKS = 1;')
        db.adapter.execute(drop, manager=True)
        yield db
        db.closeConnection()
        db.adapter.execute(drop, manager=True)
    else:
        conf = request.getfixturevalue('mssql_container')
        db = database_for('mssql', dict(conf, dbname=name), application_schemas=['alfa'])
        yield db
        db.closeConnection()
        db.adapter.execute(
            f"IF DB_ID('{name}') IS NOT NULL BEGIN "
            f'ALTER DATABASE "{name}" SET SINGLE_USER WITH ROLLBACK IMMEDIATE; '
            f'DROP DATABASE "{name}"; END', manager=True)
