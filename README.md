# Asqueel Migration

[![PyPI](https://img.shields.io/pypi/v/asqueel-migration)](https://pypi.org/project/asqueel-migration/)
[![Tests](https://github.com/asqueel-org/asqueel-migration/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/asqueel-org/asqueel-migration/actions/workflows/tests.yml)
[![Codecov](https://codecov.io/gh/asqueel-org/asqueel-migration/branch/main/graph/badge.svg)](https://app.codecov.io/gh/asqueel-org/asqueel-migration)
[![Documentation](https://readthedocs.org/projects/asqueel-migration/badge/?version=latest)](https://asqueel-migration.readthedocs.io/en/latest/)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://github.com/asqueel-org/asqueel-migration/blob/main/pyproject.toml)
[![License](https://img.shields.io/badge/License-Apache%202.0-blue)](https://github.com/asqueel-org/asqueel-migration/blob/main/LICENSE)

![Asqueel Migration](https://raw.githubusercontent.com/asqueel-org/asqueel-migration/main/assets/branding/asqueel-migration-primary.svg)

**Database schema migration engine** — compare a desired database
structure against a live database and generate (or apply) the SQL
commands that align them.

ORM-agnostic by design: the library never reads your model. You
describe the database in a normalized JSON contract — directly, or
through the friendlier **human JSON** / **XML** external formats — and
the engine does the rest: introspection, diff, DDL generation,
execution.

> Status: **Alpha** — API may change.

## Features

- **Five dialects**: PostgreSQL (primary), SQLite, DuckDB, MySQL, MSSQL — one
  reader/writer/adapter trio per dialect, capability-gated.
- **Two equivalent external formats**: human JSON and XML with a packaged
  XSD; the same model in either compiles to the identical internal
  structure.
- **Deterministic entity matching**: FK/UNIQUE/index names are
  structural hashes computed from schema + table + columns, so
  renaming never causes spurious diffs.
- **Additive compatibility check**: success means the database can host the
  application without further additive changes, not that both structures are
  identical. Extra database objects are preserved; renames are never inferred.
- **Safe by default**: destructive commands (DROP) are disabled unless
  explicitly enabled; type conversions can be forced and backed up.
- **Minimal runtime dependencies**: `dictdiffer`, plus the DB driver
  of your dialect as an optional extra.

## Install

Install from PyPI:

```bash
pip install "asqueel-migration[postgresql]"
```

Extras: `postgresql` (psycopg 3), `mysql` (PyMySQL), `mssql`
(pymssql), `duckdb` (duckdb 2.0+, Python 3.11+), `validation` (jsonschema), `docs`, `dev`, `all`.
SQLite needs no extra (stdlib driver). `all` includes all the extras listed above.
The [optional Rust engine](#optional-rust-engine) has its own `rust` extra, excluded from `all`.

## Quickstart

Version 0.7.0 adds explicit engine selection. Python remains the default.
Version 0.6.1 introduces `migration_plan` and `migrate`. Version 0.6.0 uses
`plan_migration` and `apply_migration` with `expected_plan=plan["plan_id"]`.
Those calls remain supported with a deprecation warning. The new planner
only checks conversion data on request (`analyze=True`). Execution always
checks the data. Pass the full analyzed plan to check its counts again.

```python
from asqueel_migration import (
    JsonStructureProducer, PgDatabase, migration_plan, migrate,
)

model = {
    "db": "mydb",
    "schemas": [
        {"name": "public", "tables": [
            {"name": "author", "pkey": "id", "columns": [
                {"name": "id", "dtype": "serial"},
                {"name": "name", "dtype": "A", "size": "0:120",
                 "notnull": True},
            ]},
        ]},
    ],
}

structure = JsonStructureProducer(model).get_json_struct()

db = PgDatabase({"dbname": "mydb", "host": "localhost"},
                application_schemas=["public"])
# Pre-create mydb when using public; see docs/known_limits.md.
try:
    plan = migration_plan(db, structure)
    print(plan["sql"], plan["warnings"])
    # After reviewing the plan:
    # migrate(db, structure, expected_plan=plan)
finally:
    db.closeConnection()
```

Swap `PgDatabase` for `SqliteDatabase`, `DuckdbDatabase`, `MysqlDatabase` or
`MssqlDatabase` for the other dialects.

## Describing the database

Three input formats, from the friendliest to the most technical:

1. **Human JSON** — readable JSON with names and lists, compiled by
   `JsonStructureProducer` (above).
2. **XML** — the same information described by the packaged XSD
   (`sql_model-1.0.xsd`), ideal for editors and GUIs; compiled by
   `XmlStructureProducer`. The inverse `struct_to_xml()` turns an
   introspected database back into editable XML. The producer parses XML;
   callers that need XSD validation perform it separately.
3. **Normalized JSON** — the internal contract, built directly with
   the `new_*_item` factories (the route an ORM extractor takes).

The complete format reference — columns, dtypes, foreign keys
(including multi-column), constraints, indexes with per-column sort
order and WITH options, extensions, event triggers — is in the
[Producer Guide](https://asqueel-migration.readthedocs.io/en/stable/producer_guide.html).

## How it works

```text
your model ──(producer)──► normalized JSON ──┐
                                             ├──► diff ──► SQL commands ──► apply
live database ──(reader)──► normalized JSON ─┘
```

Both sides project to the same normalized JSON (hierarchy:
`root → schemas → tables → columns/relations/constraints/indexes`,
each entity carrying `entity`, `entity_name`, `attributes`). The diff
engine (`dictdiffer`) emits added/changed/removed events; the command
builder turns them into dialect-specific DDL; the executor assembles
and applies it. The JSON Schema of the contract is packaged as
`structure-1.0.json`.

## Optional Rust engine

Python is the reference implementation and works without native bindings.
To install the separate `asqueel-migration-engine` >=0.5.1,<0.6 package alongside it, run

```bash
python -m pip install "asqueel-migration[rust]"
```

The 0.5.1 wheels support CPython 3.10+ on Linux x86-64 (glibc 2.28+) and
macOS 11+ on Apple silicon. On other platforms use the Python installation.
Select Rust explicitly on each database that should use it.

```python
from asqueel_migration import database_for, migrate

db = database_for("sqlite", {"dbname": "app.db"}, engine="rust")
migrate(db, structure)
```

- The default engine is `"python"`. There is no automatic fallback: a missing
  engine, or an engine that is not >=0.5.1,<0.6 with the contract
  `asqueel-migration/1`, raises `SqlMigrationError`.
- `connection=` accepts a `sqlite3` or `psycopg` connection of the caller, for
  SQLite and PostgreSQL. In a transaction of the caller the engine works in the
  savepoint `asqueel_migration` and does not commit. It refuses a SQLite table
  rebuild when foreign keys are on in that transaction.
- The deprecated `plan_migration` and `apply_migration` are not available with
  the Rust engine.
- An error of the database driver raises the exception of the Python driver,
  as with the Python engine: the same class, `str()` text (for PostgreSQL with
  the `LINE` context of libpq), SQLSTATE or error number. An error of the
  caller's connection raises the exception object of that connection.

## Execution safety and recovery

`applyChanges()` is atomic by default where the generated DDL supports a
transaction. PostgreSQL, SQLite and SQL Server execute extensions and all
structural changes as one DDL unit. MySQL runs best-effort because its DDL can
implicitly commit; `applyChanges()` records an explicit warning and returns
`best_effort: true`.

Database creation is always a separate manager operation and cannot be part of
the target database transaction. If creating a new database succeeds but its
DDL later fails, the empty or partially initialized database remains, while the
transactional DDL unit is rolled back where supported.

Every failure stops execution immediately and raises
`MigrationExecutionError`. Its `phase`, `rolled_back` and
`partial_state_possible` attributes describe the outcome. The same invocation
does not try to repair or reanalyse the database. Run the migration again: it
re-introspects the current database and generates only the residual additive
changes. Objects already created are retained; no DROP or rename is inferred.

| Dialect | Default DDL mode | Failure in the DDL unit |
| --- | --- | --- |
| PostgreSQL | One transaction | Rolled back |
| SQLite | One transaction on the attached connection | Rolled back on an ordinary execution error; crash-level atomicity across multiple attached files depends on SQLite journal configuration |
| DuckDB | One transaction | Rolled back |
| SQL Server | One transaction for the DDL generated by this library | Rolled back |
| MySQL | Best-effort, explicit warning | Earlier statements may remain committed |

## Database management service (0.2 migration)

The Kajenn application now lives in the separate
[asqueel-dbmanager](https://github.com/asqueel-org/asqueel-dbmanager) repository.
Install that application to use REST, generated OpenAPI, MCP, or PostgreSQL
backup/restore. This engine no longer depends on Kajenn or genro-routes.
The former `[app]` extra and `asqueel_migration.app.EditorApp` import are removed
in 0.2. Python callers and the database CLI remain in this package.

```python
from asqueel_migration import migration_plan, migrate

# db is a caller-owned PgDatabase/SqliteDatabase/etc.
# desired is normalized JSON text or a Python dictionary.
try:
    plan = migration_plan(db, desired, analyze=True)
    print(plan["sql"], plan["warnings"])
    # After reviewing the plan:
    result = migrate(db, desired, expected_plan=plan)
    assert result["verified"], result["remaining"]
finally:
    db.closeConnection()
```

`SqlMigrator(db, structure=desired)` validates and snapshots the input.
The service functions require a desired schema: `None` is rejected before
accessing the database. `SqlMigrator(db)` still supports deferred assignment.
Malformed structure containers raise `SqlValidationError` with their field
paths, including when the optional `jsonschema` dependency is absent.
The legacy `migrator.ormStructure = desired` form remains available and now
copies its input. Each preparation filters a fresh working copy; source data
and repeated warnings are preserved. To change the desired schema, assign it
again: edits to the exposed working dictionary do not update the source.

The connection's database name is the physical destination, including for
`CREATE DATABASE`. The desired structure's `root.entity_name` is a model label
and does not redirect creation to another database.

Plan identifiers cover the desired/current structure and generated commands.
They detect drift before execution, but do not prevent concurrent external DDL.
Unsupported operations block `migrate`; post-apply verification reports
remaining differences without pretending that already applied DDL was undone.
The legacy XML helpers in `editor_service` remain transport-independent.

## Modules

| Module | Responsibility |
| --- | --- |
| `structures.py` | Contract constants, entity factories, name hashing |
| `validation.py` | `StructureValidator` — JSON Schema + semantic checks |
| `json_producer.py` | Human JSON → normalized JSON |
| `xml_producer.py` | XML → normalized JSON, and back (`struct_to_xml`) |
| `service.py` | Plan, reviewed execution and convergence results |
| `editor_service.py` | DB ↔ XML round-trip service for editors |
| `diff_engine.py` | Structure comparison → typed events |
| `command_builder.py` | Events → SQL command fragments |
| `executor.py` | SQL assembly, execution, backup report |
| `migrator.py` | `SqlMigrator` — the orchestrator |
| `database.py` | Abstract `Database` / adapter interfaces |
| `readers/` | Per-dialect introspection (live DB → normalized JSON) |
| `writers/` | Per-dialect DDL generation |
| `adapters/` | Concrete `Database`/adapter pairs per dialect |

## Development checks

Install the development dependencies before running static checks:

```bash
python -m pip install -e ".[dev,postgresql]"
python -m ruff check src tests
python -m mypy src/asqueel_migration
```

The `dev` extra includes JSON Schema and PyMySQL stubs, and the pymssql driver
with its bundled Python 3 stubs. These are development dependencies; using the
migrator does not require installing every database driver. Mypy reads the
installed `dictdiffer` source because it has no published stubs.

## Documentation

For the [PyPI release](https://pypi.org/project/asqueel-migration/), use the
[stable documentation](https://asqueel-migration.readthedocs.io/en/stable/),
[dialect matrix](https://asqueel-migration.readthedocs.io/en/stable/capabilities.html)
and [known limits](https://asqueel-migration.readthedocs.io/en/stable/known_limits.html).

The [development documentation](https://asqueel-migration.readthedocs.io/en/latest/)
tracks `main` and may include unreleased features. See the
[test and release instructions](https://asqueel-migration.readthedocs.io/en/latest/maintenance.html)
and [roadmap](https://github.com/asqueel-org/asqueel-migration/blob/main/roadmap/00_INDEX.md).

## License

Apache License 2.0 — Copyright Softwell S.r.l.
See [LICENSE](LICENSE) and [NOTICE](NOTICE).

### PostgreSQL key types

**`citext` is forbidden in primary keys and at either end of a relation,
including virtual relations.** This applies to every component of a composite
key, including nullable columns. Use `text` for the key. A descriptive column
may still use PostgreSQL `citext`.

Migration checks the live PostgreSQL type before planning any DDL, even
when the application describes the column as `T`. The table attribute
`relation_keys` lists physical column names used as logical or virtual keys
without a foreign key constraint. This validation hint creates no constraint
or index. A mismatch stops the migration, even with `force`. Review the
application's equality rules and existing data before changing a physical type.
