# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
asqueel-migration: Database schema migration engine.

Compares a desired database structure (from any ORM or schema definition)
with the actual database structure (from PostgreSQL, SQLite, etc.)
and generates the SQL commands needed to align them.

The engine is ORM-agnostic: any framework can use it by providing
its schema in the normalized JSON format defined in :mod:`structures`.

Main components:

- :class:`SqlMigrator`: Orchestrator that coordinates the full migration flow.
- :mod:`readers`: Database-specific introspection (read actual DB structure).
- :mod:`writers`: Database-specific SQL generation (write migration commands).
- :mod:`adapters`: Concrete Database/BaseAdapter pairs per dialect.
- :mod:`structures`: Normalized JSON format (the contract between components).
- :mod:`diff_engine`: Structure comparison using dictdiffer.
- :mod:`command_builder`: SQL command generation from diff events.
- :mod:`executor`: SQL assembly and execution.
"""

from asqueel_migration.adapters import (
    DuckdbAdapter,
    DuckdbDatabase,
    MssqlAdapter,
    MssqlDatabase,
    MysqlAdapter,
    MysqlDatabase,
    PgAdapter,
    PgDatabase,
    RustDatabase,
    SqliteAdapter,
    SqliteDatabase,
    database_for,
)
from asqueel_migration.exceptions import MigrationExecutionError
from asqueel_migration.json_producer import JsonStructureProducer
from asqueel_migration.migrator import SqlMigrator
from asqueel_migration.service import (
    StaleMigrationPlan,
    UnsupportedMigration,
    apply_migration,
    migrate,
    migration_plan,
    plan_migration,
)
from asqueel_migration.structures import (
    FORMAT_VERSION,
    new_column_item,
    new_constraint_item,
    new_event_trigger_item,
    new_extension_item,
    new_function_item,
    new_index_item,
    new_relation_item,
    new_schema_item,
    new_structure_root,
    new_table_item,
    new_trigger_item,
)
from asqueel_migration.validation import StructureValidator
from asqueel_migration.xml_producer import XmlStructureProducer, struct_to_xml

__version__ = "0.6.1"

__all__ = [
    "FORMAT_VERSION",
    "JsonStructureProducer",
    "MssqlAdapter",
    "MssqlDatabase",
    "MigrationExecutionError",
    "MysqlAdapter",
    "MysqlDatabase",
    "PgAdapter",
    "PgDatabase",
    "RustDatabase",
    "SqliteAdapter",
    "SqliteDatabase",
    "DuckdbAdapter",
    "DuckdbDatabase",
    "SqlMigrator",
    "StaleMigrationPlan",
    "UnsupportedMigration",
    "apply_migration",
    "database_for",
    "migrate",
    "migration_plan",
    "plan_migration",
    "StructureValidator",
    "XmlStructureProducer",
    "new_column_item",
    "new_constraint_item",
    "new_event_trigger_item",
    "new_extension_item",
    "new_function_item",
    "new_trigger_item",
    "new_index_item",
    "new_relation_item",
    "new_schema_item",
    "new_structure_root",
    "new_table_item",
    "struct_to_xml",
]
