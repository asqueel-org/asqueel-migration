# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
mssql_writer.py - SQL generator for Microsoft SQL Server (T-SQL)
=================================================================

Generates T-SQL fragments and commands for SQL Server. Mirrors
:class:`PgWriter` in shape and style, adapted to Transact-SQL rules:

- ``ADD`` without the ``COLUMN`` keyword (:meth:`add_column_sql`);
- one ``ALTER TABLE`` per fragment, because T-SQL cannot mix ``ADD`` and
  ``ALTER COLUMN`` in one statement (:meth:`alter_table_commands`);
- ``ALTER COLUMN "col" <type>`` requires the full type, so NOT NULL
  toggles and USING-style conversions are not expressible and raise.

The dialect declares a reduced capability set: comments, extensions,
event triggers, deferrable FKs and index method/tablespace/with-options
are absent, so the shared migrator strips them before the diff.
"""

from asqueel_migration.exceptions import SqlMigrationError
from asqueel_migration.writers.base_writer import BaseWriter

# Mapping normalized dtype -> T-SQL type. National (Unicode) string types
# are used for text (nvarchar/nchar) so the default collation is enough.
REV_TYPES_DICT = {
    'A': 'nvarchar',
    'B': 'bit',
    'C': 'nchar',
    'D': 'date',
    'DH': 'datetime2',
    'DHZ': 'datetimeoffset',
    'H': 'time',
    'I': 'int',
    'L': 'bigint',
    'N': 'numeric',
    'O': 'varbinary(max)',
    'R': 'float',
    'T': 'nvarchar(max)',
    'jsonb': 'nvarchar(max)',
    'serial': 'int IDENTITY(1,1)',
}


TEXT_DTYPES = ('A', 'C', 'T')
NUMERIC_DTYPES = ('B', 'I', 'L', 'N', 'R')
TEMPORAL_DTYPES = ('D', 'DH', 'DHZ', 'H')

# SQL Server refuses date <-> time and every temporal <-> numeric conversion.
CONVERSION_PAIRS = frozenset(
    (old, new)
    for group in (TEXT_DTYPES + NUMERIC_DTYPES + TEMPORAL_DTYPES,)
    for old in group for new in group
    if old != new and (
        old in TEXT_DTYPES or new in TEXT_DTYPES
        or (old in NUMERIC_DTYPES and new in NUMERIC_DTYPES)
        or (old in TEMPORAL_DTYPES and new in TEMPORAL_DTYPES and {old, new} != {'D', 'H'})
    )
)


class MssqlWriter(BaseWriter):
    """SQL generation writer for Microsoft SQL Server.

    Generates fragments conforming to Transact-SQL syntax.

    Args:
        connection_params: pymssql connection kwargs for direct execution.
            If None, the writer only generates SQL without executing it.
    """

    # Pairs that SQL Server converts explicitly and implicitly. They use the
    # base procedure of the conversion loss rule.
    TYPE_CONVERSIONS: dict[tuple[str, str], str | bool | None] = dict.fromkeys(CONVERSION_PAIRS, True)

    # SQL Server supports FKs, table constraints, filtered indexes and the
    # DDL operations; it lacks the representation features stripped by the
    # shared migrator (see BaseWriter.CAPABILITIES).
    #: The bare numeric type rounds: an unsized N gets the common size.
    DEFAULT_NUMERIC_SIZE = BaseWriter.NUMERIC_SIZE_WITHOUT_SIZE

    CAPABILITIES = frozenset({
        'foreign_keys', 'table_constraints', 'index_where',
        'alter_column_type', 'drop_constraint', 'add_constraint',
        'conversion_loss_rule',
    })

    def __init__(self, connection_params=None):
        self.connection_params = connection_params

    def add_column_sql(self, column_definition):
        """T-SQL ADD (no COLUMN keyword)."""
        return f'ADD {column_definition}'

    def alter_table_commands(self, schema_name, table_name, column_fragments):
        """One ALTER TABLE per fragment.

        T-SQL cannot mix ADD and ALTER COLUMN in a single statement, so each
        fragment becomes its own ALTER TABLE.
        """
        full_table = self.table_fullname(schema_name, table_name)
        return [f'ALTER TABLE {full_table}\n{fragment};' for fragment in column_fragments]

    def column_sql_type(self, dtype, size=None):
        """Return the T-SQL type for a dtype and optional size.

        Args:
            dtype: Normalized dtype (e.g. 'T', 'I', 'N', 'C').
            size: Column size (optional).

        Returns:
            str: T-SQL type (e.g. 'nvarchar(100)', 'int', 'numeric(10,2)').
        """
        if dtype != 'N' and size:
            if ':' in size:
                size = size.split(':')[1]
                dtype = 'A'
            else:
                dtype = 'C'
        if size:
            return f'{REV_TYPES_DICT[dtype]}({size})'
        return REV_TYPES_DICT[dtype]

    def column_sql_definition(self, column_name, dtype, size=None,
                              notnull=False, default=None,
                              extra_sql=None, generated_expression=None):
        """Generate the full T-SQL definition of a column.

        Args:
            column_name: Column name.
            dtype: Normalized dtype.
            size: Column size.
            notnull: If truthy, appends NOT NULL.
            default: SQL default value.
            extra_sql: Extra SQL to append.
            generated_expression: Expression for computed columns.

        Returns:
            str: Column definition (e.g. ``"name" nvarchar(100) NOT NULL``).
        """
        sql_type = self.column_sql_type(dtype, size)
        parts = [f'{self.quote_identifier(column_name)} {sql_type}']

        if generated_expression:
            parts.append(f'AS ({generated_expression})')
        else:
            if default:
                parts.append(f'DEFAULT {default}')
            if notnull:
                parts.append('NOT NULL')
        if extra_sql:
            parts.append(extra_sql)

        return ' '.join(parts)

    def table_fullname(self, schema_name, table_name):
        """Return the quoted qualified table name (``"schema"."table"``)."""
        return f'{self.quote_identifier(schema_name)}.{self.quote_identifier(table_name)}'

    def create_db_sql(self, dbname, encoding='UNICODE'):
        """Generate CREATE DATABASE (encoding ignored: default collation)."""
        return f'CREATE DATABASE {self.quote_identifier(dbname)};'

    def create_schema_sql(self, schema_name):
        """Generate CREATE SCHEMA.

        T-SQL requires CREATE SCHEMA alone in its batch; the adapter's
        statement-splitting execute guarantees the isolation.
        """
        return f'CREATE SCHEMA {self.quote_identifier(schema_name)};'

    def alter_column_sql(self, column_name, new_sql_type):
        """Generate ALTER COLUMN with the full type (no USING)."""
        return f'ALTER COLUMN {self.quote_identifier(column_name)} {new_sql_type}'

    def conversion_cast_sql(self, expression, dtype, size=None):
        """TRY_CAST gives NULL for a value that does not convert."""
        return f'TRY_CAST({expression} AS {self.column_sql_type(dtype, size)})'

    def exact_conversion_sql(self, column, converted, old_dtype, old_size, new_dtype, new_size):
        """Compare the inverse conversion with the original value.

        Text compares with a binary collation and the same length: the
        default collation ignores case and trailing spaces.
        """
        inverse = f'CAST({converted} AS {self.column_sql_type(old_dtype, old_size)})'
        if old_dtype in TEXT_DTYPES:
            condition = (f'{inverse} COLLATE Latin1_General_BIN2 = {column} COLLATE Latin1_General_BIN2 '
                         f'AND DATALENGTH({inverse}) = DATALENGTH({column})')
        else:
            condition = f'{inverse} = {column}'
        return (f'(CASE WHEN {column} IS NULL OR ({converted} IS NOT NULL AND {condition}) '
                f'THEN 1 ELSE 0 END) = 1')

    def change_column_type_sql(self, column_name, dtype, size=None, notnull=False, default=None):
        """ALTER COLUMN repeats the nullability: without it the column becomes nullable."""
        nullability = 'NOT NULL' if notnull else 'NULL'
        return f'ALTER COLUMN {self.quote_identifier(column_name)} {self.column_sql_type(dtype, size)} {nullability}'

    def add_default_sql(self, column_name, default):
        """Generate ADD DEFAULT for an existing column (T-SQL stores it as a constraint)."""
        return f'ADD DEFAULT {default} FOR {self.quote_identifier(column_name)}'

    def count_check_sql(self, check, expected, message):
        """Return a statement that raises an error when ``check`` is not ``expected``."""
        literal = message.replace("'", "''")
        return f"IF ({check}) <> {expected} THROW 50000, N'{literal}', 1"

    def alter_column_with_conversion_sql(self, column_name, new_sql_type,
                                         conversion_expression):
        """T-SQL has no ALTER COLUMN ... USING; conversions are unsupported."""
        raise SqlMigrationError(
            'MSSQL does not support ALTER COLUMN with a conversion expression'
        )

    def add_not_null_sql(self, column_name):
        """NOT NULL toggle needs the full type in T-SQL ALTER COLUMN: unsupported.

        Setting NOT NULL requires ``ALTER COLUMN "col" <type> NOT NULL`` (the
        type cannot be omitted), which this method does not receive; tests
        avoid notnull changes.
        """
        raise SqlMigrationError(
            'MSSQL ALTER COLUMN requires the full type; NOT NULL toggle is '
            'not expressible here'
        )

    def drop_not_null_sql(self, column_name):
        """Dropping NOT NULL needs the full type in T-SQL ALTER COLUMN: unsupported."""
        raise SqlMigrationError(
            'MSSQL ALTER COLUMN requires the full type; NOT NULL toggle is '
            'not expressible here'
        )

    def constraint_sql(self, constraint_name, constraint_type, columns=None,
                       check_clause=None):
        """Generate a CONSTRAINT definition (UNIQUE or CHECK).

        Args:
            constraint_name: Constraint name.
            constraint_type: "UNIQUE" or "CHECK".
            columns: Column list (for UNIQUE).
            check_clause: Clause (for CHECK).

        Returns:
            str: SQL constraint definition.
        """
        if constraint_type == "UNIQUE":
            columns_str = ', '.join(self.quote_identifier(col) for col in columns)
            return f'CONSTRAINT {self.quote_identifier(constraint_name)} UNIQUE ({columns_str})'
        elif constraint_type == "CHECK":
            return f'CONSTRAINT {self.quote_identifier(constraint_name)} CHECK ({check_clause})'
        raise ValueError(f"Unsupported constraint type: {constraint_type}")

    def drop_constraint_sql(self, constraint_name):
        """Generate DROP CONSTRAINT."""
        return f'DROP CONSTRAINT {self.quote_identifier(constraint_name)}'

    def foreign_key_sql(self, fk_name, columns, related_table, related_schema,
                        related_columns, on_delete=None, on_update=None,
                        deferrable=False, initially_deferred=False):
        """Generate a FOREIGN KEY definition.

        RESTRICT is mapped to NO ACTION (T-SQL has no RESTRICT); the
        deferrable arguments are ignored (T-SQL FKs are never deferrable).

        Args:
            fk_name: FK constraint name.
            columns: Source columns.
            related_table: Target table.
            related_schema: Target schema.
            related_columns: Target columns.
            on_delete: ON DELETE action.
            on_update: ON UPDATE action.
            deferrable: Ignored.
            initially_deferred: Ignored.

        Returns:
            str: Full FK definition.
        """
        columns_str = ', '.join(self.quote_identifier(col) for col in columns)
        related_columns_str = ', '.join(self.quote_identifier(col) for col in related_columns)
        on_delete_str = f" ON DELETE {self._fk_action(on_delete)}" if on_delete else ""
        on_update_str = f" ON UPDATE {self._fk_action(on_update)}" if on_update else ""
        return (
            f'CONSTRAINT {self.quote_identifier(fk_name)} FOREIGN KEY ({columns_str}) '
            f'REFERENCES {self.quote_identifier(related_schema)}.{self.quote_identifier(related_table)} '
            f'({related_columns_str})'
            f'{on_delete_str}{on_update_str}'
        )

    def _fk_action(self, action):
        """Map a referential action to T-SQL (RESTRICT has no equivalent)."""
        if action and action.upper() == 'RESTRICT':
            return 'NO ACTION'
        return action

    def drop_index_sql(self, schema_name, table_name, index_name):
        q = self.quote_identifier
        return f'DROP INDEX {q(index_name)} ON {q(schema_name)}.{q(table_name)};'

    def create_index_sql(self, schema_name, table_name, columns,
                         index_name=None, unique=False, method=None,
                         with_options=None, tablespace=None, where=None):
        """Generate CREATE INDEX.

        method/tablespace/with_options arrive stripped by the migrator and
        are ignored; ``where`` produces a filtered index.

        Args:
            schema_name: Schema name.
            table_name: Table name.
            columns: Dict {column: sort_order} or list of columns.
            index_name: Index name.
            unique: If True, UNIQUE index.
            method: Ignored.
            with_options: Ignored.
            tablespace: Ignored.
            where: Filter condition (filtered index).

        Returns:
            str: CREATE INDEX command.
        """
        q = self.quote_identifier
        if isinstance(columns, dict):
            column_defs = []
            for column, order in columns.items():
                if order:
                    column_defs.append(f'{q(column)} {order}')
                else:
                    column_defs.append(q(column))
            column_list = ", ".join(column_defs)
        else:
            column_list = ", ".join(q(col) for col in columns)

        where_clause = f"WHERE {where}" if where else ""
        full_table_name = f'{q(schema_name)}.{q(table_name)}'
        unique_clause = ' UNIQUE ' if unique else " "

        sql = f"CREATE{unique_clause}INDEX {q(index_name)} ON {full_table_name} ({column_list})"
        return sql + (f" {where_clause}" if where_clause else '') + ';'

    def drop_table_pkey_sql(self, schema_name, table_name):
        """Generate DROP of the PRIMARY KEY constraint.

        The constraint name follows the reader's convention
        ``<table>_pkey`` so drop/add round-trips are stable.
        """
        full_table = self.table_fullname(schema_name, table_name)
        constraint = self.quote_identifier(table_name + '_pkey')
        return f'ALTER TABLE {full_table} DROP CONSTRAINT {constraint};'

    def add_table_pkey_sql(self, schema_name, table_name, pkeys):
        """Generate ADD PRIMARY KEY."""
        full_table = self.table_fullname(schema_name, table_name)
        columns = ', '.join(self.quote_identifier(col.strip()) for col in pkeys.split(','))
        constraint = self.quote_identifier(table_name + '_pkey')
        return (
            f'ALTER TABLE {full_table} ADD CONSTRAINT {constraint} '
            f'PRIMARY KEY ({columns});'
        )

    def comment_on_column_sql(self, schema_name, table_name, column_name,
                              comment):
        """Comments are stripped by the migrator; never reached for MSSQL."""
        raise SqlMigrationError('MSSQL dialect does not support column comments')

    def comment_on_table_sql(self, schema_name, table_name, comment):
        """Comments are stripped by the migrator; never reached for MSSQL."""
        raise SqlMigrationError('MSSQL dialect does not support table comments')

    def create_extension_sql(self, extension_name):
        """Extensions are stripped by the migrator; never reached for MSSQL."""
        raise SqlMigrationError('MSSQL dialect does not support extensions')

    def execute(self, sql, auto_commit=False, manager=False):
        """Execution belongs to the adapter, not the writer."""
        raise SqlMigrationError('MssqlWriter does not execute SQL; use the adapter')
