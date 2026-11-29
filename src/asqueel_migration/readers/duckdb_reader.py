# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
duckdb_reader.py - DuckDB introspection
=======================================

Reads the catalog functions ``duckdb_schemas()``, ``duckdb_tables()``,
``duckdb_columns()``, ``duckdb_constraints()`` and ``duckdb_indexes()`` of
the current database.

- Text columns read as ``T`` without size: DuckDB stores no text length.
- A ``BIGINT`` column with the default ``nextval('<schema>.<table>_<column>_seq')``
  reads as ``serial`` without default. Another ``nextval`` default stays a default.
- Foreign keys reference a table of the same schema; their actions are
  always ``NO ACTION``.
- Index columns come from the stored ``CREATE INDEX`` text.
- CHECK constraints and generated columns are not read.
"""

import os
import re
from collections import defaultdict

from asqueel_migration.exceptions import NonExistingDbException, SqlConnectionException
from asqueel_migration.readers.base_reader import BaseReader
from asqueel_migration.writers.duckdb_writer import serial_default

DUCKDB_TYPES_DICT = {
    'BIGINT': 'L',
    'BLOB': 'O',
    'BOOLEAN': 'B',
    'DATE': 'D',
    'DOUBLE': 'R',
    'FLOAT': 'R',
    'INTEGER': 'I',
    'JSON': 'jsonb',
    'SMALLINT': 'I',
    'TIME': 'H',
    'TIME WITH TIME ZONE': 'HZ',
    'TIMESTAMP': 'DH',
    'TIMESTAMP WITH TIME ZONE': 'DHZ',
    'TINYINT': 'I',
    'VARCHAR': 'T',
}

COLUMNS_SQL = """
    SELECT s.schema_name, t.table_name, c.column_name, c.data_type, c.is_nullable,
           c.column_default, c.comment, t.comment
    FROM duckdb_schemas() s
    LEFT JOIN duckdb_tables() t
      ON t.database_name = s.database_name AND t.schema_name = s.schema_name AND NOT t.temporary
    LEFT JOIN duckdb_columns() c
      ON c.database_name = t.database_name AND c.schema_name = t.schema_name AND c.table_name = t.table_name
    WHERE s.database_name = current_database() AND s.schema_name IN ({placeholders})
    ORDER BY s.schema_name, t.table_name, c.column_index
"""

CONSTRAINTS_SQL = """
    SELECT schema_name, table_name, constraint_type, constraint_name,
           constraint_column_names, referenced_table, referenced_column_names
    FROM duckdb_constraints()
    WHERE database_name = current_database() AND schema_name IN ({placeholders})
      AND constraint_type IN ('PRIMARY KEY', 'UNIQUE', 'FOREIGN KEY')
    ORDER BY schema_name, table_name, constraint_index
"""

INDEXES_SQL = """
    SELECT schema_name, table_name, index_name, is_unique, sql
    FROM duckdb_indexes()
    WHERE database_name = current_database() AND schema_name IN ({placeholders})
    ORDER BY schema_name, table_name, index_name
"""

DECIMAL_RE = re.compile(r'^DECIMAL\((\d+),\s*(\d+)\)$')


class DuckdbReader(BaseReader):
    """Introspection reader for a DuckDB database file (see module docstring)."""

    def __init__(self, connection_params=None):
        super().__init__(connection_params)
        self._conn = None

    @property
    def dbname(self):
        return self.connection_params['dbname']

    def connect(self):
        """Open the database file; a missing file raises NonExistingDbException."""
        import duckdb  # optional dependency (duckdb extra)

        if not os.path.exists(self.dbname):
            raise NonExistingDbException(self.dbname)
        try:
            self._conn = duckdb.connect(self.dbname)
        except duckdb.Error as error:
            raise SqlConnectionException(self.dbname, original_error=error) from error

    def close(self):
        if self._conn is not None:
            self._conn.close()
        self._conn = None

    def _fetch(self, sql, schemas):
        schemas = list(schemas)
        placeholders = ', '.join('?' for _ in schemas)
        return self._conn.execute(sql.format(placeholders=placeholders), schemas).fetchall()

    @staticmethod
    def _reverse_type(data_type):
        """Return ``(dtype, size)`` for a DuckDB ``data_type`` text."""
        match = DECIMAL_RE.match(data_type)
        if match:
            return 'N', f'{match.group(1)},{match.group(2)}'
        return DUCKDB_TYPES_DICT.get(data_type, 'T'), None

    def fetch_base_structure(self, schemas):
        columns = []
        for row in self._fetch(COLUMNS_SQL, schemas):
            (schema_name, table_name, column_name, data_type, is_nullable,
             column_default, comment, table_comment) = row
            col = {
                '_pg_schema_name': schema_name,
                '_pg_table_name': table_name,
                'name': column_name,
                '_pg_is_nullable': 'YES' if is_nullable or column_name is None else 'NO',
            }
            if column_name is not None:
                dtype, size = self._reverse_type(data_type)
                if dtype == 'L' and column_default == serial_default(schema_name, table_name, column_name):
                    dtype, column_default = 'serial', None
                col.update({'dtype': dtype, 'sqldefault': column_default, 'comment': comment,
                            '_pg_table_comment': table_comment})
                if size is not None:
                    col['size'] = size
            columns.append(col)
        return columns

    def fetch_constraints(self, schemas):
        constraints = defaultdict(lambda: defaultdict(dict))
        for row in self._fetch(CONSTRAINTS_SQL, schemas):
            (schema_name, table_name, constraint_type, constraint_name,
             columns, referenced_table, referenced_columns) = row
            table_constraints = constraints[(schema_name, table_name)]
            if constraint_type == 'PRIMARY KEY':
                table_constraints['PRIMARY KEY'] = {
                    'constraint_name': constraint_name, 'constraint_type': 'PRIMARY KEY',
                    'columns': list(columns),
                }
            elif constraint_type == 'UNIQUE':
                table_constraints['UNIQUE'][constraint_name] = {
                    'constraint_name': constraint_name, 'constraint_type': 'UNIQUE',
                    'columns': list(columns),
                }
            else:
                table_constraints['FOREIGN KEY'][constraint_name] = {
                    'constraint_name': constraint_name,
                    'constraint_type': 'FOREIGN KEY',
                    'columns': list(columns),
                    'related_schema': schema_name,
                    'related_table': referenced_table,
                    'related_columns': list(referenced_columns),
                    'on_update': 'NO ACTION',
                    'on_delete': 'NO ACTION',
                    'deferrable': False,
                    'initially_deferred': False,
                }
        return constraints

    @staticmethod
    def _index_columns(index_sql):
        """Return the ordered ``{column: sort_order}`` map from a CREATE INDEX text."""
        body = index_sql[index_sql.index('(', index_sql.upper().index(' ON ')) + 1:index_sql.rindex(')')]
        columns = {}
        for part in body.split(','):
            words = part.strip().rsplit(None, 1)
            order = None
            if len(words) == 2 and words[1].upper() in ('ASC', 'DESC'):
                order = 'DESC' if words[1].upper() == 'DESC' else None
                part = words[0]
            name = part.strip()
            if name.startswith('"') and name.endswith('"'):
                name = name[1:-1].replace('""', '"')
            columns[name] = order
        return columns

    def fetch_indexes(self, schemas):
        indexes = defaultdict(dict)
        for schema_name, table_name, index_name, is_unique, sql in self._fetch(INDEXES_SQL, schemas):
            indexes[(schema_name, table_name)][index_name] = {
                'unique': bool(is_unique),
                'columns': self._index_columns(sql),
                'constraint_type': None,
                'where': None,
            }
        return indexes

    def fetch_extensions(self):
        return {}

    def fetch_event_triggers(self):
        return {}

    def is_empty_column(self, schema_name, table_name, column_name):
        """Return True if the column contains only NULL values."""
        sql = (f'SELECT count(*) = 0 FROM {self.quote_identifier(schema_name)}.'
               f'{self.quote_identifier(table_name)} WHERE {self.quote_identifier(column_name)} IS NOT NULL')
        try:
            self.connect()
            return bool(self._conn.execute(sql).fetchone()[0])
        finally:
            self.close()
