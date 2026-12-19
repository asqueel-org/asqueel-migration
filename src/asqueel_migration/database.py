"""
database.py - Database abstraction layer
==========================================

Provides the ``Database`` and ``BaseAdapter`` classes that define
the ``self.db`` / ``self.db.adapter`` interface used by the migration
modules (command_builder, executor, readers, migrator).

Concrete adapters delegate SQL generation to a :class:`BaseWriter`,
introspection to a :class:`BaseReader`, and execute SQL through their
database driver. Database facades provide connection settings and schema
selection without depending on an ORM or application server.
"""

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .writers.base_writer import BaseWriter


class BaseAdapter(ABC):
    """Abstract adapter exposing the interface consumed by the migration modules.

    Subclasses (e.g. ``PgAdapter``) wire each method to the appropriate
    reader or writer implementation.

    Attributes:
        TYPE_CONVERSIONS: dict mapping ``(old_dtype, new_dtype)`` to
            conversion rules (None, True, or a USING expression string).
    """

    writer: "BaseWriter"
    TYPE_CONVERSIONS: dict[tuple[str, str], str | bool | None] = {}
    # Directional adoption pairs (actual, desired): existing storage already
    # satisfies the model, so preserve it without conversion DDL.
    TYPE_COMPATIBILITY: frozenset[tuple[str, str]] = frozenset()
    supports_atomic_ddl = False

    # -- SQL generation (delegated to writer) --------------------------------

    @abstractmethod
    def createDbSql(self, dbname, encoding='UNICODE'):
        ...

    @abstractmethod
    def createSchemaSql(self, schema_name):
        ...

    @abstractmethod
    def columnSqlType(self, dtype, size=None):
        ...

    @abstractmethod
    def columnSqlDefinition(self, column_name, dtype, size=None,
                            notnull=False, default=None,
                            extra_sql=None, generated_expression=None):
        ...

    @abstractmethod
    def adaptSqlName(self, name):
        ...

    @abstractmethod
    def struct_constraint_sql(self, constraint_name, constraint_type,
                              columns=None, check_clause=None, **kwargs):
        ...

    @abstractmethod
    def struct_foreign_key_sql(self, fk_name, columns, related_table,
                               related_schema, related_columns,
                               on_delete=None, on_update=None,
                               deferrable=False, initially_deferred=False):
        ...

    @abstractmethod
    def struct_create_index_sql(self, schema_name, table_name, columns,
                                index_name=None, unique=False, method=None,
                                with_options=None, tablespace=None,
                                where=None):
        ...

    def struct_drop_index_sql(self, schema_name, table_name, index_name):
        return self.writer.drop_index_sql(schema_name, table_name, index_name)

    def struct_rename_index_sql(self, schema_name, table_name, old_name, new_name):
        return self.writer.rename_index_sql(schema_name, table_name, old_name, new_name)

    @abstractmethod
    def struct_create_extension_sql(self, extension_name):
        ...

    @abstractmethod
    def struct_comment_on_column_sql(self, schema_name, table_name,
                                     column_name, comment):
        ...

    @abstractmethod
    def struct_comment_on_table_sql(self, schema_name, table_name, comment):
        ...

    @abstractmethod
    def struct_drop_table_pkey_sql(self, schema_name, table_name):
        ...

    @abstractmethod
    def struct_add_table_pkey_sql(self, schema_name, table_name, pkeys):
        ...

    @abstractmethod
    def struct_alter_column_sql(self, column_name, new_sql_type, **kwargs):
        ...

    @abstractmethod
    def struct_alter_column_with_conversion_sql(self, column_name,
                                                 new_sql_type,
                                                 conversion_expression,
                                                 **kwargs):
        ...

    @abstractmethod
    def struct_add_not_null_sql(self, column_name, **kwargs):
        ...

    @abstractmethod
    def struct_drop_not_null_sql(self, column_name, **kwargs):
        ...

    @abstractmethod
    def struct_drop_constraint_sql(self, constraint_name, **kwargs):
        ...

    @abstractmethod
    def struct_add_column_sql(self, column_definition):
        ...

    @abstractmethod
    def struct_alter_table_commands(self, schema_name, table_name,
                                    column_fragments):
        ...

    def struct_is_empty_column(self, schema_name, table_name, column_name):
        return self.reader.is_empty_column(schema_name, table_name, column_name)

    def conversion_refusal(self, schema_name, table_name, column_name):
        """Return why the dialect cannot change the type of this column, or None."""
        return None

    def foreign_key_index(self, schema_name, table_name, constraint_name):
        """Return the index that the dialect created for a foreign key, or None.

        The migration drops that index with the foreign key.
        """
        return None

    @property
    @abstractmethod
    def reader(self):
        """Return the introspection reader (:class:`BaseReader`) for this dialect."""
        ...

    @property
    @abstractmethod
    def capabilities(self):
        """Return the dialect capability set (see ``BaseWriter.CAPABILITIES``)."""
        ...

    # -- Execution (delegated to reader/connection) --------------------------

    @abstractmethod
    def execute(self, sql, autoCommit=False, manager=False):
        ...

    @abstractmethod
    def connect(self):
        ...


class Database(ABC):
    """Abstract database object exposing the ``self.db`` interface.

    Provides access to the adapter and to database-level queries
    used by the migrator and database readers.
    """

    def migrationPlan(self, structure, *, analyze=False, **options):
        """Return the proposed changes for a normalized structure."""
        from .service import migration_plan

        return migration_plan(self, structure, analyze=analyze, **options)

    def migrate(self, structure, *, expected_plan=None, **options):
        """Apply immediately or check a reviewed plan before execution."""
        from .service import migrate

        return migrate(self, structure, expected_plan=expected_plan, **options)

    @property
    @abstractmethod
    def adapter(self):
        """Return the database adapter instance."""
        ...

    @abstractmethod
    def get_dbname(self):
        ...

    @abstractmethod
    def execute(self, sql):
        ...

    @abstractmethod
    def getApplicationSchemas(self):
        ...

    @abstractmethod
    def readOnlySchemas(self):
        ...

    @abstractmethod
    def getTenantSchemas(self):
        ...
