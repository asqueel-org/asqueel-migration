# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
adapters - Concrete Database/BaseAdapter pairs per dialect
===========================================================

Each dialect contributes one module: PostgreSQL, SQLite, DuckDB, MySQL,
Microsoft SQL Server.
"""

from asqueel_migration.adapters.duckdb_adapter import DuckdbAdapter, DuckdbDatabase
from asqueel_migration.adapters.mssql_adapter import MssqlAdapter, MssqlDatabase
from asqueel_migration.adapters.mysql_adapter import MysqlAdapter, MysqlDatabase
from asqueel_migration.adapters.pg_adapter import PgAdapter, PgDatabase
from asqueel_migration.adapters.sqlite_adapter import SqliteAdapter, SqliteDatabase
from asqueel_migration.engine import ENGINES, RustDatabase
from asqueel_migration.exceptions import SqlMigrationError

# GenroPy implementation names (``gnr.sql.adapters.gnr<name>``) and their facades.
DATABASE_CLASSES = {
    'duckdb': DuckdbDatabase,
    'mssql': MssqlDatabase,
    'mysql': MysqlDatabase,
    'postgres': PgDatabase,
    'postgres3': PgDatabase,
    'sqlite': SqliteDatabase,
}


def database_for(implementation, connection_params, *, application_schemas=None,
                 read_only_schemas=None, tenant_schemas=None, connection=None, engine='python'):
    """Return the database facade of a GenroPy implementation name.

    ``'name:module'`` names the implementation before the colon, as legacy.
    ``connection`` is a caller's sqlite3 connection (see
    :class:`SqliteDatabase`); the other facades open their own.
    ``engine`` selects the engine: ``'python'`` (this package) or
    ``'rust'`` (see :mod:`asqueel_migration.engine`).
    """
    if engine not in ENGINES:
        raise SqlMigrationError(f"Unknown migration engine {engine!r}: use 'python' or 'rust'")
    name = implementation.partition(':')[0]
    if name not in DATABASE_CLASSES:
        raise SqlMigrationError(f'Unsupported migration backend: {implementation}')
    if engine == 'rust':
        return RustDatabase(implementation, connection_params, application_schemas=application_schemas,
                            read_only_schemas=read_only_schemas, tenant_schemas=tenant_schemas,
                            connection=connection)
    kwargs = {}
    if connection is not None:
        if name != 'sqlite':
            raise SqlMigrationError(f'Only SQLite migrates through a caller connection, not {implementation}')
        kwargs['connection'] = connection
    return DATABASE_CLASSES[name](connection_params, application_schemas=application_schemas,
                                  read_only_schemas=read_only_schemas,
                                  tenant_schemas=tenant_schemas, **kwargs)


__all__ = [
    "DATABASE_CLASSES",
    "DuckdbAdapter",
    "DuckdbDatabase",
    "MssqlAdapter",
    "MssqlDatabase",
    "MysqlAdapter",
    "MysqlDatabase",
    "PgAdapter",
    "RustDatabase",
    "PgDatabase",
    "SqliteAdapter",
    "SqliteDatabase",
    "database_for",
]
