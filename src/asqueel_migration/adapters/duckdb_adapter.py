# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
duckdb_adapter.py - Concrete DuckDB adapter/database pair
==========================================================

``DuckdbAdapter`` wires DDL generation to :class:`DuckdbWriter` and
introspection to :class:`DuckdbReader`; ``DuckdbDatabase`` is the facade.
The ``duckdb`` driver is the optional ``duckdb`` extra.

``connection_params = {'dbname': '/abs/path/base.duckdb'}`` names the
database file. Schemas are DuckDB schemas inside that file. The file is
created by the first migration.

DDL runs in one transaction: DuckDB rolls back ALTER, CREATE and DROP.
DuckDB refuses most ALTER TABLE operations on a table with an index, on a
column of a PRIMARY KEY or UNIQUE constraint, and on a table that a
foreign key references. ``conversion_refusal`` detects these cases before
a type change, so the plan records them as skipped changes.
"""

import os

from asqueel_migration.database import BaseAdapter, Database
from asqueel_migration.exceptions import SqlConnectionException, SqlMigrationError
from asqueel_migration.readers.duckdb_reader import DuckdbReader
from asqueel_migration.writers.duckdb_writer import DuckdbWriter


class DuckdbAdapter(BaseAdapter):
    """DuckDB adapter: DuckdbWriter for DDL, DuckdbReader for introspection."""

    TYPE_CONVERSIONS = DuckdbWriter.TYPE_CONVERSIONS
    supports_atomic_ddl = True

    def __init__(self, database):
        self.database = database
        self.writer = DuckdbWriter()
        self._reader = None

    def connect(self, manager=False, autocommit=False):
        """Open the database file, creating it and its folder if missing."""
        import duckdb  # optional dependency (duckdb extra)

        dbname = self.database.get_dbname()
        os.makedirs(os.path.dirname(os.path.abspath(dbname)), exist_ok=True)
        try:
            return duckdb.connect(dbname)
        except duckdb.Error as error:
            raise SqlConnectionException(dbname, original_error=error) from error

    def execute(self, sql, autoCommit=False, manager=False):
        """Run a SQL script in one transaction; any error rolls it back."""
        connection = self.connect()
        try:
            connection.execute('BEGIN TRANSACTION')
            connection.execute(sql)
            connection.execute('COMMIT')
        except Exception:
            connection.execute('ROLLBACK')
            raise
        finally:
            connection.close()

    @property
    def reader(self):
        if self._reader is None:
            self._reader = DuckdbReader(self.database.connection_params())
        return self._reader

    @property
    def capabilities(self):
        return self.writer.CAPABILITIES

    def conversion_refusal(self, schema_name, table_name, column_name):
        """Return why DuckDB cannot change the type of this column, or None."""
        reasons = (
            ('SELECT count(*) FROM duckdb_indexes() WHERE database_name = current_database() '
             'AND schema_name = ? AND table_name = ?', (schema_name, table_name),
             'the table has an index'),
            ("SELECT count(*) FROM duckdb_constraints() WHERE database_name = current_database() "
             "AND schema_name = ? AND table_name = ? AND constraint_type IN ('PRIMARY KEY', 'UNIQUE') "
             "AND list_contains(constraint_column_names, ?)", (schema_name, table_name, column_name),
             'the column is part of a PRIMARY KEY or UNIQUE constraint'),
            ("SELECT count(*) FROM duckdb_constraints() WHERE database_name = current_database() "
             "AND schema_name = ? AND constraint_type = 'FOREIGN KEY' AND referenced_table = ?",
             (schema_name, table_name), 'a foreign key references the table'),
        )
        for sql, parameters, reason in reasons:
            if self.database.execute(sql, parameters).fetchone()[0]:
                return f'DuckDB cannot change the column type: {reason}; create the table again'
        return None

    # -- SQL generation (delegated to DuckdbWriter) ---------------------------

    def createDbSql(self, dbname, encoding='UNICODE'):
        return self.writer.create_db_sql(dbname)

    def createSchemaSql(self, schema_name):
        if schema_name == 'main':
            return ''
        return self.writer.create_schema_sql(schema_name)

    def columnSqlType(self, dtype, size=None):
        return self.writer.column_sql_type(dtype, size=size)

    def columnSqlDefinition(self, column_name, dtype, size=None,
                            notnull=False, default=None,
                            extra_sql=None, generated_expression=None):
        return self.writer.column_sql_definition(
            column_name, dtype, size=size, notnull=notnull, default=default,
            extra_sql=extra_sql, generated_expression=generated_expression)

    def adaptSqlName(self, name):
        return self.writer.quote_identifier(name)

    def struct_constraint_sql(self, constraint_name, constraint_type,
                              columns=None, check_clause=None, **kwargs):
        return self.writer.constraint_sql(constraint_name, constraint_type,
                                          columns=columns, check_clause=check_clause)

    def struct_foreign_key_sql(self, fk_name, columns, related_table,
                               related_schema, related_columns,
                               on_delete=None, on_update=None,
                               deferrable=False, initially_deferred=False):
        return self.writer.foreign_key_sql(
            fk_name, columns, related_table, related_schema, related_columns,
            on_delete=on_delete, on_update=on_update,
            deferrable=deferrable, initially_deferred=initially_deferred)

    def struct_create_index_sql(self, schema_name, table_name, columns,
                                index_name=None, unique=False, method=None,
                                with_options=None, tablespace=None, where=None):
        return self.writer.create_index_sql(
            schema_name, table_name, columns, index_name=index_name, unique=unique,
            method=method, with_options=with_options, tablespace=tablespace, where=where)

    def struct_create_extension_sql(self, extension_name):
        return self.writer.create_extension_sql(extension_name)

    def struct_comment_on_column_sql(self, schema_name, table_name, column_name, comment):
        return self.writer.comment_on_column_sql(schema_name, table_name, column_name, comment)

    def struct_comment_on_table_sql(self, schema_name, table_name, comment):
        return self.writer.comment_on_table_sql(schema_name, table_name, comment)

    def struct_drop_table_pkey_sql(self, schema_name, table_name):
        return self.writer.drop_table_pkey_sql(schema_name, table_name)

    def struct_add_table_pkey_sql(self, schema_name, table_name, pkeys):
        return self.writer.add_table_pkey_sql(schema_name, table_name, pkeys)

    def struct_alter_column_sql(self, column_name, new_sql_type, **kwargs):
        return self.writer.alter_column_sql(column_name, new_sql_type)

    def struct_alter_column_with_conversion_sql(self, column_name, new_sql_type,
                                                conversion_expression, **kwargs):
        return self.writer.alter_column_with_conversion_sql(column_name, new_sql_type,
                                                            conversion_expression)

    def struct_add_not_null_sql(self, column_name, **kwargs):
        return self.writer.add_not_null_sql(column_name)

    def struct_drop_not_null_sql(self, column_name, **kwargs):
        return self.writer.drop_not_null_sql(column_name)

    def struct_drop_constraint_sql(self, constraint_name, **kwargs):
        return self.writer.drop_constraint_sql(constraint_name)

    def struct_add_column_sql(self, column_definition):
        return self.writer.add_column_sql(column_definition)

    def struct_alter_table_commands(self, schema_name, table_name, column_fragments):
        return self.writer.alter_table_commands(schema_name, table_name, column_fragments)


class DuckdbDatabase(Database):
    """DuckDB database facade.

    ``connection_params = {'dbname': '/abs/path/base.duckdb'}``; the schema
    lists name DuckDB schemas inside that file.
    """

    def __init__(self, connection_params, application_schemas=None,
                 read_only_schemas=None, tenant_schemas=None):
        self._connection_params = dict(connection_params)
        if 'dbname' not in self._connection_params:
            raise SqlMigrationError("connection_params must include 'dbname'")
        self._application_schemas = list(application_schemas or [])
        self._read_only_schemas = list(read_only_schemas or [])
        self._tenant_schemas = list(tenant_schemas or [])
        self._adapter = DuckdbAdapter(self)
        self._connection = None

    @property
    def adapter(self):
        return self._adapter

    def get_dbname(self):
        return self._connection_params['dbname']

    def connection_params(self, manager=False):
        return dict(self._connection_params)

    def getApplicationSchemas(self):
        return self._application_schemas

    def readOnlySchemas(self):
        return self._read_only_schemas

    def getTenantSchemas(self):
        return self._tenant_schemas

    def startup(self):
        """Open the persistent connection lazily (legacy ``db.startup()``)."""
        if self._connection is None:
            self._connection = self._adapter.connect()

    def execute(self, sql, parameters=()):
        self.startup()
        return self._connection.execute(sql, parameters)

    def commit(self):
        """DuckDB statements on the persistent connection run in autocommit."""

    def closeConnection(self):
        if self._connection is not None:
            self._connection.close()
        self._connection = None
