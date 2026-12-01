# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
mssql_adapter.py - Concrete Microsoft SQL Server adapter/database pair
=======================================================================

``MssqlAdapter`` wires DDL generation to :class:`MssqlWriter` and
introspection to :class:`MssqlReader`; ``MssqlDatabase`` is the
:class:`Database` facade consumers instantiate. pymssql is required at
connection time only (optional ``mssql`` extra).

``execute`` splits the incoming SQL script into individual statements and
runs them one by one on a single connection: this satisfies the T-SQL
rule that ``CREATE SCHEMA`` must be alone in its batch while retaining one
transaction for the complete migration DDL unit.
"""

from asqueel_migration.database import BaseAdapter, Database
from asqueel_migration.exceptions import (
    NonExistingDbException,
    SqlConnectionException,
    SqlMigrationError,
)
from asqueel_migration.readers import MssqlReader
from asqueel_migration.writers import MssqlWriter


class MssqlAdapter(BaseAdapter):
    """SQL Server adapter: MssqlWriter for DDL, MssqlReader for introspection, pymssql for execution."""

    TYPE_CONVERSIONS = MssqlWriter.TYPE_CONVERSIONS
    supports_atomic_ddl = True

    def __init__(self, database):
        self.database = database
        self.writer = MssqlWriter()
        self._reader = None

    # -- Connections ---------------------------------------------------------

    def connect(self, manager=False, autocommit=False):
        """Open a pymssql connection with the #655 error taxonomy.

        A missing database (message contains "Cannot open database") raises
        :class:`NonExistingDbException`; any other failure raises
        :class:`SqlConnectionException`. ``SET QUOTED_IDENTIFIER ON`` is
        issued so double-quoted identifiers parse consistently.
        """
        import pymssql  # optional dependency (mssql extra)
        params = dict(self.database.connection_params(manager=manager))
        dbname = params.pop('dbname', None)
        if dbname is not None:
            params['database'] = dbname
        try:
            connection = pymssql.connect(autocommit=autocommit, **params)
        except pymssql.OperationalError as error:
            if 'cannot open database' in str(error).lower():
                raise NonExistingDbException(self.database.get_dbname()) from error
            raise SqlConnectionException(
                self.database.get_dbname(), original_error=error
            ) from error
        with connection.cursor() as cursor:
            cursor.execute('SET QUOTED_IDENTIFIER ON')
        return connection

    def split_statements(self, sql):
        """Split a SQL script into individual statements.

        Statements are separated by a ``;`` at end of line; empty fragments
        are ignored. T-SQL cannot batch several DDL statements (e.g.
        ``CREATE SCHEMA``) together, so each is executed on its own.
        """
        statements = []
        for chunk in sql.split(';\n'):
            statement = chunk.strip().rstrip(';').strip()
            if statement:
                statements.append(statement)
        return statements

    def execute(self, sql, autoCommit=False, manager=False):
        """Run a (possibly multi-statement) SQL script on a fresh connection.

        The script is split into individual statements executed one by one;
        manager connections use autocommit (CREATE DATABASE cannot run in a
        transaction).
        """
        autocommit = autoCommit or manager
        connection = self.connect(manager=manager, autocommit=autocommit)
        try:
            with connection.cursor() as cursor:
                for statement in self.split_statements(sql):
                    cursor.execute(statement)
            if not autocommit:
                connection.commit()
        except Exception:
            if not autocommit:
                connection.rollback()
            raise
        finally:
            connection.close()

    def conversion_refusal(self, schema_name, table_name, column_name):
        """Return why SQL Server cannot change the type of this column, or None.

        ALTER COLUMN fails when an index, a foreign key or a CHECK constraint
        depends on the column.
        """
        def literal(value):
            return "N'" + value.replace("'", "''") + "'"

        target = (f"c.object_id = OBJECT_ID({literal(f'[{schema_name}].[{table_name}]')}) "
                  f"AND c.name = {literal(column_name)}")
        reasons = (
            ('SELECT count(*) FROM sys.index_columns ic JOIN sys.columns c '
             'ON c.object_id = ic.object_id AND c.column_id = ic.column_id WHERE ' + target,
             'an index, PRIMARY KEY or UNIQUE constraint uses the column'),
            ('SELECT count(*) FROM sys.foreign_key_columns fk JOIN sys.columns c '
             'ON (c.object_id = fk.parent_object_id AND c.column_id = fk.parent_column_id) '
             'OR (c.object_id = fk.referenced_object_id AND c.column_id = fk.referenced_column_id) '
             'WHERE ' + target, 'a foreign key uses the column'),
            ('SELECT count(*) FROM sys.check_constraints cc JOIN sys.columns c '
             'ON c.object_id = cc.parent_object_id AND c.column_id = cc.parent_column_id WHERE ' + target,
             'a CHECK constraint uses the column'),
        )
        try:
            for sql, reason in reasons:
                if self.database.execute(sql).fetchone()[0]:
                    return f'SQL Server cannot change the column type: {reason}'
        finally:
            self.database.commit()
        return None

    def default_constraint(self, schema_name, table_name, column_name):
        """Return the name of the DEFAULT constraint of a column, or None.

        SQL Server refuses DROP COLUMN and a type change in ALTER COLUMN
        while a DEFAULT constraint uses the column.
        """
        def literal(value):
            return "N'" + value.replace("'", "''") + "'"

        try:
            row = self.database.execute(
                'SELECT dc.name FROM sys.default_constraints dc JOIN sys.columns c '
                'ON c.object_id = dc.parent_object_id AND c.column_id = dc.parent_column_id '
                f"WHERE c.object_id = OBJECT_ID({literal(f'[{schema_name}].[{table_name}]')}) "
                f'AND c.name = {literal(column_name)}').fetchone()
        finally:
            self.database.commit()
        return row[0] if row else None

    # -- Introspection (delegated to MssqlReader) -----------------------------

    @property
    def reader(self):
        """Lazily build the MssqlReader bound to this database's connection params."""
        if self._reader is None:
            self._reader = MssqlReader(self.database.connection_params())
        return self._reader

    @property
    def capabilities(self):
        """Dialect capability set, declared by the writer."""
        return self.writer.CAPABILITIES

    # -- SQL generation (delegated to MssqlWriter) ----------------------------

    def createDbSql(self, dbname, encoding='UNICODE'):
        return self.writer.create_db_sql(dbname, encoding=encoding)

    def createSchemaSql(self, schema_name):
        return self.writer.create_schema_sql(schema_name)

    def columnSqlType(self, dtype, size=None):
        return self.writer.column_sql_type(dtype, size=size)

    def columnSqlDefinition(self, column_name, dtype, size=None,
                            notnull=False, default=None,
                            extra_sql=None, generated_expression=None):
        return self.writer.column_sql_definition(
            column_name, dtype, size=size, notnull=notnull, default=default,
            extra_sql=extra_sql, generated_expression=generated_expression
        )

    def adaptSqlName(self, name):
        return self.writer.quote_identifier(name)

    def struct_constraint_sql(self, constraint_name, constraint_type,
                              columns=None, check_clause=None, **kwargs):
        return self.writer.constraint_sql(
            constraint_name, constraint_type,
            columns=columns, check_clause=check_clause
        )

    def struct_foreign_key_sql(self, fk_name, columns, related_table,
                               related_schema, related_columns,
                               on_delete=None, on_update=None,
                               deferrable=False, initially_deferred=False):
        return self.writer.foreign_key_sql(
            fk_name, columns, related_table, related_schema, related_columns,
            on_delete=on_delete, on_update=on_update,
            deferrable=deferrable, initially_deferred=initially_deferred
        )

    def struct_create_index_sql(self, schema_name, table_name, columns,
                                index_name=None, unique=False, method=None,
                                with_options=None, tablespace=None,
                                where=None):
        return self.writer.create_index_sql(
            schema_name, table_name, columns,
            index_name=index_name, unique=unique, method=method,
            with_options=with_options, tablespace=tablespace, where=where
        )

    def struct_create_extension_sql(self, extension_name):
        return self.writer.create_extension_sql(extension_name)

    def struct_comment_on_column_sql(self, schema_name, table_name,
                                     column_name, comment):
        return self.writer.comment_on_column_sql(
            schema_name, table_name, column_name, comment
        )

    def struct_comment_on_table_sql(self, schema_name, table_name, comment):
        return self.writer.comment_on_table_sql(schema_name, table_name, comment)

    def struct_drop_table_pkey_sql(self, schema_name, table_name):
        return self.writer.drop_table_pkey_sql(schema_name, table_name)

    def struct_add_table_pkey_sql(self, schema_name, table_name, pkeys):
        return self.writer.add_table_pkey_sql(schema_name, table_name, pkeys)

    def struct_alter_column_sql(self, column_name, new_sql_type, **kwargs):
        return self.writer.alter_column_sql(column_name, new_sql_type)

    def struct_alter_column_with_conversion_sql(self, column_name,
                                                new_sql_type,
                                                conversion_expression,
                                                **kwargs):
        return self.writer.alter_column_with_conversion_sql(
            column_name, new_sql_type, conversion_expression
        )

    def struct_add_not_null_sql(self, column_name, **kwargs):
        return self.writer.add_not_null_sql(column_name)

    def struct_drop_not_null_sql(self, column_name, **kwargs):
        return self.writer.drop_not_null_sql(column_name)

    def struct_drop_constraint_sql(self, constraint_name, **kwargs):
        return self.writer.drop_constraint_sql(constraint_name)

    def struct_add_column_sql(self, column_definition):
        return self.writer.add_column_sql(column_definition)

    def struct_alter_table_commands(self, schema_name, table_name,
                                    column_fragments):
        return self.writer.alter_table_commands(
            schema_name, table_name, column_fragments
        )


class MssqlDatabase(Database):
    """Production Microsoft SQL Server database facade.

    Consumers pass pymssql connection kwargs (``dbname`` required) and the
    schema lists; the migrator reads schemas through the getter methods.
    """

    def __init__(self, connection_params, application_schemas=None,
                 read_only_schemas=None, tenant_schemas=None):
        self._connection_params = dict(connection_params)
        if 'dbname' not in self._connection_params:
            raise SqlMigrationError("connection_params must include 'dbname'")
        self._application_schemas = list(application_schemas or [])
        self._read_only_schemas = list(read_only_schemas or [])
        self._tenant_schemas = list(tenant_schemas or [])
        self._adapter = MssqlAdapter(self)
        self._connection = None

    @property
    def adapter(self):
        return self._adapter

    def get_dbname(self):
        return self._connection_params['dbname']

    def connection_params(self, manager=False):
        """pymssql connection kwargs; ``manager`` targets the ``master`` DB."""
        params = dict(self._connection_params)
        if manager:
            params['dbname'] = 'master'
        return params

    # -- Schemas seen by the migrator -----------------------------------------

    def getApplicationSchemas(self):
        return self._application_schemas

    def readOnlySchemas(self):
        return self._read_only_schemas

    def getTenantSchemas(self):
        return self._tenant_schemas

    # -- Persistent connection ------------------------------------------------

    def startup(self):
        """Open the persistent connection lazily (legacy ``db.startup()``)."""
        if self._connection is None:
            self._connection = self._adapter.connect()

    def execute(self, sql):
        self.startup()
        cursor = self._connection.cursor()
        cursor.execute(sql)
        return cursor

    def commit(self):
        if self._connection is not None:
            self._connection.commit()

    def closeConnection(self):
        if self._connection is not None:
            self._connection.close()
        self._connection = None
