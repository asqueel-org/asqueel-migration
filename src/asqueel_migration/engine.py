# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
engine.py - Selection of the migration engine
===============================================

``database_for(..., engine="rust")`` returns a :class:`RustDatabase`. Its
``migrationPlan`` and ``migrate``, and the service functions
:func:`~asqueel_migration.migration_plan` and
:func:`~asqueel_migration.migrate` on it, run the Rust engine of the
package ``asqueel-migration-engine``. The Rust engine is a translation of
this package: the same plans, plan identifiers, SQL, results and
exceptions.

Without ``connection`` the Rust engine opens its own connections, as the
Python facades do. With ``connection`` (a ``sqlite3`` or ``psycopg``
connection) every statement runs on that connection. If the connection is
in a transaction, the engine works in the savepoint ``asqueel_migration``
and does not end that transaction. A SQLite table rebuild in a transaction
of the caller needs ``PRAGMA foreign_keys=OFF`` before that transaction.

The engine is never selected silently: a missing or incompatible
``asqueel-migration-engine`` raises :class:`SqlMigrationError`.
"""

import importlib
import json

from asqueel_migration.exceptions import (
    MigrationExecutionError,
    NonExistingDbException,
    SqlConnectionException,
    SqlMigrationError,
    SqlValidationError,
)

#: The engines that ``database_for`` accepts.
ENGINES = ('python', 'rust')

#: The exchange contract of the Rust engine.
CONTRACT = 'asqueel-migration/1'

#: The ``major.minor`` version of ``asqueel-migration-engine`` that this package needs.
RUST_ENGINE_SERIES = '0.5'

RUST_ENGINE_PACKAGE = 'asqueel-migration-engine'


def load_rust_engine():
    """Import the Rust engine and check its version and contract."""
    try:
        engine = importlib.import_module('asqueel_migration_engine')
    except ImportError as error:
        raise SqlMigrationError(
            f"engine='rust' needs the package {RUST_ENGINE_PACKAGE} {RUST_ENGINE_SERIES}.x; "
            f"install it with: pip install 'asqueel-migration[rust]'") from error
    version = getattr(engine, '__version__', '')
    contract = getattr(engine, 'CONTRACT', '')
    if version.rsplit('.', 1)[0] != RUST_ENGINE_SERIES or contract != CONTRACT:
        raise SqlMigrationError(
            f'{RUST_ENGINE_PACKAGE} {version} (contract {contract}) does not match: '
            f'asqueel-migration needs {RUST_ENGINE_SERIES}.x with contract {CONTRACT}')
    return engine


def _encode(value):
    """The value encoding of the session contract ``asqueel-migration-session/1``."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return list(bytes(value))
    if isinstance(value, (list, tuple)):
        return [_encode(item) for item in value]
    if value is None or isinstance(value, (bool, int, float, str, dict)):
        return value
    return str(value)


class SqliteSession:
    """The session of a caller's ``sqlite3`` connection."""

    def __init__(self, connection):
        self.connection = connection

    def query(self, sql, parameters):
        rows = self.connection.execute(sql, json.loads(parameters)).fetchall()
        return json.dumps([[_encode(value) for value in row] for row in rows])

    def batch(self, sql):
        self.connection.execute(sql)

    def in_transaction(self):
        return self.connection.in_transaction


class PgSession:
    """The session of a caller's ``psycopg`` connection.

    A connection without autocommit opens a transaction at its first
    statement: the engine then works in a savepoint and the caller commits.
    """

    def __init__(self, connection):
        self.connection = connection

    def query(self, sql, parameters):
        import psycopg

        with psycopg.RawCursor(self.connection) as cursor:
            cursor.execute(sql, json.loads(parameters) or None)
            rows = cursor.fetchall() if cursor.description else []
        return json.dumps([[_encode(value) for value in row] for row in rows])

    def batch(self, sql):
        self.connection.execute(sql)

    def in_transaction(self):
        import psycopg

        return self.connection.info.transaction_status != psycopg.pq.TransactionStatus.IDLE


def _session(name, implementation, connection):
    if name == 'sqlite':
        return SqliteSession(connection)
    if name in ('postgres', 'postgres3'):
        return PgSession(connection)
    raise SqlMigrationError(
        f'Only SQLite and PostgreSQL migrate through a caller connection, not {implementation}')


def _raise(error):
    """Raise the exception of a contract error."""
    from asqueel_migration.service import StaleMigrationPlan, UnsupportedMigration

    kind, message = error['type'], error['message']
    if kind == 'SqlValidationError':
        raise SqlValidationError(error['errors'])
    if kind == 'SqlConnectionException':
        raise SqlConnectionException(error['dbname'], error['original_error'])
    if kind == 'MigrationExecutionError':
        raise MigrationExecutionError(error['phase'], error['original_error'],
                                      rolled_back=error['rolled_back'],
                                      partial_state_possible=error['partial_state_possible'])
    classes = {
        'SqlMigrationError': SqlMigrationError,
        'NonExistingDbException': NonExistingDbException,
        'StaleMigrationPlan': StaleMigrationPlan,
        'UnsupportedMigration': UnsupportedMigration,
        'ValueError': ValueError,
        'TypeError': TypeError,
    }
    if kind not in classes:
        raise SqlMigrationError(f'{kind}: {message}')
    raise classes[kind](message)


class RustDatabase:
    """The database facade of the Rust engine (see the module documentation)."""

    engine = 'rust'

    def __init__(self, implementation, connection_params, *, application_schemas=None,
                 read_only_schemas=None, tenant_schemas=None, connection=None):
        name = implementation.partition(':')[0]
        if 'dbname' not in connection_params:
            raise SqlMigrationError("connection_params must include 'dbname'")
        self._engine = load_rust_engine()
        self.implementation = implementation
        self._connection_params = dict(connection_params)
        self.application_schemas = list(application_schemas or [])
        self.read_only_schemas = list(read_only_schemas or [])
        self.tenant_schemas = list(tenant_schemas or [])
        self.borrowed_connection = connection
        self._session = None if connection is None else _session(name, implementation, connection)

    def get_dbname(self):
        return self._connection_params['dbname']

    def connection_params(self, manager=False):  # noqa: ARG002 - the signature of Database
        return dict(self._connection_params)

    def closeConnection(self):
        """The Rust engine closes its own connections at the end of each call."""

    def run(self, op, structure=None, *, expected_plan=None, **options):
        """Send one request of the contract and return its result."""
        request = {'contract': CONTRACT, 'op': op, 'options': options}
        if op != 'catalog':
            request['structure'] = structure
        if expected_plan is not None:
            request['expected_plan'] = expected_plan
        job = {'backend': self.implementation, 'connection': self._connection_params,
               'application_schemas': self.application_schemas,
               'read_only_schemas': self.read_only_schemas,
               'tenant_schemas': self.tenant_schemas, 'request': request}
        response = json.loads(self._engine.run(json.dumps(job), self._session))
        if not response['ok']:
            _raise(response['error'])
        return response['result']

    def migrationPlan(self, structure, *, analyze=False, **options):
        """Return the proposed changes for a normalized structure."""
        return self.run('migration_plan', structure, analyze=analyze, **options)

    def migrate(self, structure, *, expected_plan=None, **options):
        """Apply immediately or check a reviewed plan before execution."""
        return self.run('migrate', structure, expected_plan=expected_plan, **options)

    def catalog(self):
        """Return the normalized structure of the live database."""
        return self.run('catalog')['catalog']
