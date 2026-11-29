# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
duckdb_writer.py - SQL generator for DuckDB
============================================

DuckDB is used mainly for local statistical analysis. A table can be
created again when a change is not supported, so the writer covers creation
and additive changes, and refuses the rest with explicit errors.

Type map
--------

All text dtypes become ``VARCHAR``: DuckDB does not enforce or store a text
length. An unsized ``N`` becomes ``DECIMAL(38,10)`` (see
``BaseWriter.NUMERIC_SIZE_WITHOUT_SIZE``), so
the read-back size is stable. ``serial`` becomes ``BIGINT`` with the default
``nextval('<schema>.<table>_<column>_seq')``. The migration creates that
sequence before the column and drops it after the column.

Capabilities
------------

Foreign keys and UNIQUE constraints are created only with the table: DuckDB
has no ``ADD FOREIGN KEY`` and no ``DROP CONSTRAINT``. Comments are
supported. Type changes follow the conversion loss rule with ``TRY_CAST``.
One ALTER TABLE carries one action.
"""

from asqueel_migration._sql import quote_identifier
from asqueel_migration.exceptions import SqlMigrationError
from asqueel_migration.writers.base_writer import BaseWriter

TEXT_DTYPES = ('A', 'C', 'P', 'T', 'X', 'Z')

REV_TYPES_DICT = {
    'B': 'BOOLEAN',
    'D': 'DATE',
    'DH': 'TIMESTAMP',
    'DHZ': 'TIMESTAMP WITH TIME ZONE',
    'H': 'TIME',
    'HZ': 'TIME WITH TIME ZONE',
    'I': 'INTEGER',
    'L': 'BIGINT',
    'N': 'DECIMAL',
    'O': 'BLOB',
    'R': 'FLOAT',
    'serial': 'BIGINT',
    'jsonb': 'JSON',
    **dict.fromkeys(TEXT_DTYPES, 'VARCHAR'),
}


# Every pair among these dtypes converts with TRY_CAST: a value that does not
# convert becomes NULL, and the loss rule counts it as a lost value.
CONVERTIBLE = ('B', 'D', 'DH', 'DHZ', 'H', 'I', 'L', 'N', 'R', 'T')


def serial_sequence_name(schema_name, table_name, column_name):
    """Return the quoted full name of the sequence of a ``serial`` column."""
    return f'{quote_identifier(schema_name)}.{quote_identifier(f"{table_name}_{column_name}_seq")}'


def serial_default(schema_name, table_name, column_name):
    """Return the default of a ``serial`` column, as DuckDB stores it."""
    literal = serial_sequence_name(schema_name, table_name, column_name).replace("'", "''")
    return f"nextval('{literal}')"


class DuckdbWriter(BaseWriter):
    """SQL generator for DuckDB (see module docstring)."""

    TYPE_CONVERSIONS: dict[tuple[str, str], str | bool | None] = {
        (old, new): 'TRY_CAST({column_name} AS {new_sql_type})'
        for old in CONVERTIBLE for new in CONVERTIBLE if old != new
    }

    ALTER_USING = True

    CAPABILITIES = frozenset({
        'foreign_keys', 'inline_foreign_keys', 'unique_constraints', 'comments',
        'alter_column_type', 'conversion_loss_rule', 'serial_sequence',
    })

    #: DuckDB stores no text length: the desired structure drops it.
    TEXT_SIZE_STORED = False

    DEFAULT_NUMERIC_SIZE = BaseWriter.NUMERIC_SIZE_WITHOUT_SIZE

    def column_sql_type(self, dtype, size=None):
        if dtype in TEXT_DTYPES:
            return 'VARCHAR'
        if dtype == 'N':
            return f'DECIMAL({size or self.DEFAULT_NUMERIC_SIZE})'
        if dtype not in REV_TYPES_DICT:
            raise SqlMigrationError(f'dtype {dtype} is not supported by DuckDB')
        return REV_TYPES_DICT[dtype]

    def column_sql_definition(self, column_name, dtype, size=None,
                              notnull=False, default=None,
                              extra_sql=None, generated_expression=None):
        if generated_expression:
            raise SqlMigrationError('Generated columns are not supported by the DuckDB migration')
        parts = [f'{self.quote_identifier(column_name)} {self.column_sql_type(dtype, size)}']
        if default:
            parts.append(f'DEFAULT {default}')
        if notnull:
            parts.append('NOT NULL')
        if extra_sql:
            parts.append(extra_sql)
        return ' '.join(parts)

    def table_fullname(self, schema_name, table_name):
        return f'{self.quote_identifier(schema_name)}.{self.quote_identifier(table_name)}'

    def alter_table_commands(self, schema_name, table_name, column_fragments):
        """Emit one ALTER TABLE per fragment (DuckDB allows one action each)."""
        full_table = self.table_fullname(schema_name, table_name)
        return [f'ALTER TABLE {full_table}\n{fragment};' for fragment in column_fragments]

    def create_db_sql(self, dbname, encoding='UNICODE'):
        return 'SELECT 1;'

    def create_schema_sql(self, schema_name):
        return f'CREATE SCHEMA {self.quote_identifier(schema_name)};'

    def alter_column_sql(self, column_name, new_sql_type):
        return f'ALTER COLUMN {self.quote_identifier(column_name)} TYPE {new_sql_type}'

    def alter_column_with_conversion_sql(self, column_name, new_sql_type, conversion_expression):
        return (f'ALTER COLUMN {self.quote_identifier(column_name)} TYPE {new_sql_type} '
                f'USING {conversion_expression}')

    def add_not_null_sql(self, column_name):
        return f'ALTER COLUMN {self.quote_identifier(column_name)} SET NOT NULL'

    def drop_not_null_sql(self, column_name):
        return f'ALTER COLUMN {self.quote_identifier(column_name)} DROP NOT NULL'

    def constraint_sql(self, constraint_name, constraint_type, columns=None, check_clause=None):
        if constraint_type != 'UNIQUE':
            raise SqlMigrationError(f'{constraint_type} constraints are not supported by the DuckDB migration')
        columns_sql = ', '.join(self.quote_identifier(column) for column in columns)
        return f'CONSTRAINT {self.quote_identifier(constraint_name)} UNIQUE ({columns_sql})'

    def drop_constraint_sql(self, constraint_name):
        raise SqlMigrationError('DROP CONSTRAINT is not supported by DuckDB')

    def foreign_key_sql(self, fk_name, columns, related_table, related_schema,
                        related_columns, on_delete=None, on_update=None,
                        deferrable=False, initially_deferred=False):
        """Inline FOREIGN KEY for CREATE TABLE (DuckDB has no ADD FOREIGN KEY)."""
        for action in (on_delete, on_update):
            if action and action.upper() != 'NO ACTION':
                raise SqlMigrationError(f'Foreign key action {action} is not supported by DuckDB')
        q = self.quote_identifier
        local = ', '.join(q(column) for column in columns)
        remote = ', '.join(q(column) for column in related_columns)
        return (f'CONSTRAINT {q(fk_name)} FOREIGN KEY ({local}) '
                f'REFERENCES {q(related_schema)}.{q(related_table)} ({remote})')

    def create_index_sql(self, schema_name, table_name, columns,
                         index_name=None, unique=False, method=None,
                         with_options=None, tablespace=None, where=None):
        q = self.quote_identifier
        if isinstance(columns, dict):
            column_list = ', '.join(f'{q(column)} {order}' if order else q(column)
                                    for column, order in columns.items())
        else:
            column_list = ', '.join(q(column) for column in columns)
        unique_clause = ' UNIQUE ' if unique else ' '
        return (f'CREATE{unique_clause}INDEX {q(index_name)} '
                f'ON {self.table_fullname(schema_name, table_name)} ({column_list});')

    def drop_table_pkey_sql(self, schema_name, table_name):
        raise SqlMigrationError('Dropping a primary key is not supported by DuckDB')

    def add_table_pkey_sql(self, schema_name, table_name, pkeys):
        raise SqlMigrationError('Changing a primary key is not supported by the DuckDB migration')

    def create_serial_sequence_sql(self, schema_name, table_name, column_name):
        """Return the CREATE SEQUENCE statement for a ``serial`` column."""
        return f'CREATE SEQUENCE {serial_sequence_name(schema_name, table_name, column_name)}'

    def drop_serial_sequence_sql(self, schema_name, table_name, column_name):
        """Return the DROP SEQUENCE statement for a removed ``serial`` column."""
        return f'DROP SEQUENCE {serial_sequence_name(schema_name, table_name, column_name)}'

    def serial_default(self, schema_name, table_name, column_name):
        """Return the default of a ``serial`` column."""
        return serial_default(schema_name, table_name, column_name)

    def create_extension_sql(self, extension_name):
        raise SqlMigrationError('Extensions are not managed by the DuckDB migration')

    def comment_on_column_sql(self, schema_name, table_name, column_name, comment):
        return (f'COMMENT ON COLUMN {self.table_fullname(schema_name, table_name)}.'
                f'{self.quote_identifier(column_name)} IS {self._comment_literal(comment)}')

    def comment_on_table_sql(self, schema_name, table_name, comment):
        return f'COMMENT ON TABLE {self.table_fullname(schema_name, table_name)} IS {self._comment_literal(comment)}'

    @staticmethod
    def _comment_literal(comment):
        if comment is None:
            return 'NULL'
        return "'" + str(comment).replace("'", "''") + "'"

    def count_check_sql(self, check, expected, message):
        """Return a statement that aborts the transaction when ``check`` is not ``expected``."""
        literal = message.replace("'", "''")
        return f"SELECT CASE WHEN ({check}) <> {expected} THEN error('{literal}') END"

    def execute(self, sql, auto_commit=False, manager=False):
        raise SqlMigrationError('DuckdbWriter does not execute SQL; use DuckdbAdapter.execute')
