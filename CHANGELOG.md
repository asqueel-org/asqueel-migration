# Changelog

All notable changes to asqueel-migration are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow
[Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.7.5] — 2027-01-02

### Added

- Accept the optional `root.days` calendar definition. The Rust engine
  plans and fills missing dates. The Python engine rejects calendar
  requests explicitly before applying changes.
- Require asqueel-migration-engine 0.5.3 or later in the 0.5 series for
  the optional Rust extra.

## [0.7.4] — 2026-12-31

### Fixed

- Preserve the unique flag when reading SQLite indexes.
- Match explicitly declared MySQL unique indexes by name and ordered
  columns without counting the same object again as a constraint.
- Avoid redundant index recreation after a successful migration or retry.

### Changed

- The optional `rust` extra requires `asqueel-migration-engine>=0.5.2,<0.6`
  for the same index fixes. Python remains the default engine.

## [0.7.3] — 2026-12-25

### Fixed

- Infer the PostgreSQL `vector` extension from `VEC` columns in the Python
  migration engine, including direct model inputs (#56). Activate it once
  before dependent DDL when needed. The server must have pgvector available
  and the database role must be allowed to create the extension.

## [0.7.2] — 2026-12-23

### Fixed

- Reject declared and physical PostgreSQL `citext` keys before planning DDL.
  Check both ends of relations, including logical and virtual keys listed in
  `relation_keys`. Descriptive columns remain supported.

## [0.7.1] — 2026-12-22

### Added

- Install the optional 0.5.x native engine with `pip install "asqueel-migration[rust]"`.
  Both the default installation and `[all]` keep Python as the only bundled engine.
  Select Rust explicitly with `engine="rust"`.

## [0.7.0] — 2026-12-22

### Added

- Select the migration engine with `database_for(..., engine="python" | "rust")`.
  Python remains the default. Rust requires a separately installed 0.5.x
  engine wheel with contract `asqueel-migration/1`. Missing or incompatible
  engines fail explicitly.
- Use `migration_plan` and `migrate` with the Rust facade, including reviewed
  plans and caller-owned SQLite and PostgreSQL connections. Preserve custom
  row factories. The deprecated service pair remains Python-only.

### Changed

- The PostgreSQL extra requires psycopg 3.2 or newer for RawCursor support.

## [0.6.1] — 2026-12-20

### Added

- Run `migrate` immediately or pass a reviewed plan or identifier. Database
  facades expose `migrationPlan` and `migrate`.
- Preview structural conversions without scanning data. Request counts with
  `migration_plan(..., analyze=True)` and pass the full plan to review them.

### Deprecated

- `plan_migration` and `apply_migration` remain available with their original
  eager planning and mandatory review contract. Use `migration_plan` and
  `migrate` for new callers.

### Changed

- Group conversion checks by table. PostgreSQL holds table locks from
  validation through DDL. SQLite reserves the writer during rebuilds (#53).
- Reuse the validated structure for verification when existing columns are
  unchanged. Avoid an extra catalog read for supported empty plans with
  default options (#54).

## [0.6.0] — 2026-12-18

### Added

- PostgreSQL per-key index operator classes in JSON and XML, including
  pgvector HNSW and IVFFlat introspection and replacement planning (#50).

## [0.5.1] — 2026-12-17

### Fixed

- Preserve PostgreSQL pgvector dimensions when generating and reading
  `VEC` columns. Reject invalid dimensions and incompatible changes to
  existing vectors. Include declared extensions in the initial database plan.

## [0.5.0] — 2026-12-17

### Added

- PostgreSQL support for SQL and PL/pgSQL functions, overloads and table triggers in
  normalized JSON, human JSON and XML. The reviewed migration plan includes
  program changes and optional transactional backfills.
- Optional name prefix to scope managed functions and triggers. Existing
  recipes without program declarations leave these objects unmanaged.
  Removing programs requires explicit removal permission.

## [0.4.0] — 2026-11-29

### Changed

- **Breaking (PostgreSQL `force` and `backup`):** a column type change follows
  the conversion loss rule. A value is lost when the inverse conversion does not
  give back the original value: `'0042'` and `42.50` to integer both lose a value.
  - Default mode: a lossy change is the skipped change `lossless_column_conversion`,
    and apply refuses it. Before, planning raised `SqlMigrationError`, and
    `numeric` to `integer` rounded with no block.
  - `force`: each lost value becomes NULL. A value is never rounded.
  - `backup`: as `force`, and `<column>_bck` keeps the original values with the
    original type. The column exists only when a value is lost. Before, the
    backup was the text column `<column>__<dtype>`, always created.

  Whoever upgrades must expect NULL instead of rounded values with `force`, and
  read backups from `<column>_bck` instead of `<column>__<dtype>`.
- PostgreSQL: a conversion with no lost value runs in every mode, also on a
  populated column. Before, the default mode blocked every `USING` conversion.
- PostgreSQL: a size-only change follows the same rule. `numeric(10,2)` to
  `numeric(10,0)` with 42.50 and `varchar(10)` to `varchar(3)` with `'abcdef'`
  each lose a value. A widening or an exact shrink keeps the plain `ALTER TYPE`.
- A NOT NULL column or a used backup name blocks a lossy change. Automatic
  column removal keeps a `<column>_bck` column (comment `asqueel:conversion-backup`).
- The DDL unit checks the planned count of lost values before commit.
  `verifyConversionBackups()` reads no data.
- **Breaking (MySQL and SQL Server type and size changes):** a dtype change or
  a size reduction follows the conversion loss rule, with `force` and `backup`
  as on PostgreSQL. Before, planning raised `SqlMigrationError`. The type change
  repeats the nullability and the default of the column. MySQL commits each DDL
  statement: the lost value check runs before any value changes, and the plan
  shows a warning. On a dialect without a backup marker comment, automatic
  column removal keeps `<column>_bck` while `<column>` exists.
  - A pair with no conversion (SQL Server: date and time, temporal and numeric)
    is the skipped change `alter_column_type` on a populated column. An empty
    column changes as before.
  - SQL Server: a type change on a column that an index, a foreign key or a
    CHECK constraint uses is the skipped change `alter_column_type`. A longer
    text column is the exception.
- **Breaking (`allow_removals`):** the migration also drops the tables, indexes
  and foreign keys that the desired structure does not have. Before, it dropped
  only columns. Foreign keys go first and tables last; no drop uses CASCADE.
  MySQL drops the index that it created for a dropped foreign key. SQLite and
  DuckDB cannot drop a foreign key: the removal, and the removal of a table that
  a kept table references, is the skipped change `drop_constraint`.
- An `N` column without size is `numeric(38,10)` on MySQL, SQL Server and
  DuckDB. Their bare numeric type rounds (`(10,0)`, `(18,0)`, `(18,3)`), and a
  value is never rounded. An existing MySQL or SQL Server column created without
  size widens to `(38,10)` without loss. PostgreSQL and SQLite keep a bare
  `numeric`.

### Added

- SQLite column type conversion among text (T/A/C), integer (I/L), real (R) and
  numeric (N), on ordinary columns that are not primary key columns. It follows
  the conversion loss rule, with `force` and `backup` as on PostgreSQL.
- The SQLite conversion rebuilds the table with short statements under
  `BEGIN IMMEDIATE`. It keeps `sqlite_sequence`, indexes and triggers, and runs
  `foreign_key_check` on every attached file before commit.
- DuckDB backend: `DuckdbDatabase`, `database_for('duckdb', ...)` and the extra
  `asqueel-migration[duckdb]` (`duckdb>=2.0`, Python 3.11 or later). It reads the
  catalog, creates tables and applies additive changes. Type changes follow the
  conversion loss rule.
- DuckDB `serial` is `BIGINT` with a sequence. The migration creates the sequence
  before the column, drops it after the column or the table, and reads it back
  as `serial`.
- `MysqlReader` reads `smallint`, `mediumint`, `tinytext`, `binary`, `varbinary`,
  `tinyblob` and `mediumblob` with their dtype. `MssqlReader` reads `varchar`,
  `char`, `smallint`, `tinyint`, `real`, `datetime`, `smalldatetime`, `binary`
  and `image` with their dtype. Before, all of them were read as `T`.

### Fixed

- SQL Server: an `N` column without size converges and keeps its decimals
  (asqueel-migration#34). MySQL had the same defect.
- PostgreSQL: a size change together with a dtype change no longer emits its own
  `ALTER TYPE`.
- SQLite: scripts are split with `sqlite3.complete_statement`, so trigger bodies
  with semicolons stay whole.

## [0.3.5] — 2026-10-23

- Read generated columns: `SqliteReader` uses `PRAGMA table_xinfo` and takes the
  expression from the stored CREATE TABLE text; `PgReader` reads
  `generation_expression`. A changed generated expression is recorded as skipped
  `alter_generated_expression` ("explicit migration required"); expressions that
  differ only in spacing and comments (SQLite) or in PostgreSQL deparsing are
  equal. MySQL and SQL Server readers still omit generated expressions and record
  nothing.
- `SqliteDatabase(..., connection=conn)` reads and applies DDL through a caller's
  sqlite3 connection (for example `:memory:`) and never closes it; applying
  requires the connection outside a transaction.
- `plan_migration` and `apply_migration` accept `force`, `backup` and
  `ignore_constraint_name`. `apply_migration` returns `backups`, the report of
  `verifyConversionBackups()`; with a backup column kept, the post-apply
  comparison runs without removals.
- A plan is not `empty` when a generated expression changed, although no SQL is
  planned.
- `database_for(implementation, connection_params, ...)` returns the facade of a
  GenroPy implementation name (`postgres`, `postgres3`, `sqlite`, `mysql`, `mssql`;
  `name:module` accepted).

## [0.3.1] — 2026-10-20

- Fix a deadlock of `verifyConversionBackups()` on PostgreSQL: the backup-column
  read is committed before the `DROP COLUMN`, which runs on a separate
  connection. The report keeps its shape; a failed verification still stores
  the error text in `error`.

## [0.3.0] — 2026-10-19

- **Breaking (SQLite):** attached schemas use `<folder of the main file>/<schema>.db`,
  as the GenroPy legacy SQLite adapter. The 0.2 layout `<stem>_<schema>.db` is no
  longer read: rename existing schema files before upgrading.
- Create the missing folder of the SQLite main file when the database is created.
- Write the GenroPy legacy SQLite type names: `A` → `character varying`,
  `C` → `character`, `DH` → `timestamp`, `X` → `blob` (`DHZ`, `H` unchanged).
  Sizes keep their form (`character varying(n)`, `character(n)`, `numeric(p,s)`).
- Read both the legacy names and the 0.2 names (`varchar`, `char`,
  `timestamp without time zone`) as the same dtype: tables written by 0.2 show
  no differences after the upgrade.

## [0.2.3] — 2026-10-18

- Create SQLite foreign keys with `DEFERRABLE` / `INITIALLY DEFERRED` on new
  tables, following the PostgreSQL writer: `initially_deferred` applies only
  together with `deferrable`. A self-referencing deferred FK lets a child row be
  inserted before its parent inside one transaction.
- Read SQLite FK deferral from the stored `CREATE TABLE` text, in table-constraint
  and column-constraint form, so a deferred FK converges on the next plan.
  Changing the deferral of an existing FK remains a gated table rebuild.

## [0.2.2] — 2026-10-15

- Remove column UNIQUE using the actual constraint and index names from the
  database catalog, following GenroPy #1425. Qualify standalone index drops by
  schema, remove all objects enforcing that column's uniqueness, and preserve
  ordinary indexes. Repeated preparation converges and duplicate values are
  accepted after the removal.
- Recognize simple single-column UNIQUE indexes as column uniqueness while
  preserving explicitly declared index names, ordering and options. Partial,
  expression and multi-column indexes retain their separate semantics.

- Add PostgreSQL `serial4` declarations across JSON/XML contracts, SQL generation
  and introspection. Preserve existing SERIAL4 sequences/data and legacy `I`
  adoption; retain `serial` as SERIAL8. Refuse implicit SERIAL4 conversions (#25);
  explicit SERIAL4-to-SERIAL8 migration is tracked separately in #27.

- Fix SQLite `main` migration to use the configured file and recognize legacy
  `TIMESTAMP` declarations without changing stored data (#20, #22).
- Create and introspect same-schema foreign keys and composite UNIQUE constraints
  on new SQLite tables; reject unsupported existing-table changes (#21, #24).
- Expose `SqlMigrator.skipped` and plan `skipped_changes` as structured omissions,
  preserving warning strings and legacy plan `skipped` (#15).
- Make mypy blocking, document gradual typing enforcement, use a single Hatch
  version source, complete the `all` extra and validate release artifacts on PRs
  (#4, #5).
- Publish a dialect matrix, known limits and current milestone status (#2).

## [0.2.1] — 2026-10-12

- Use the connection's database name for creation even when the desired
  structure carries a different model label.
- Reject missing service inputs before database access, and report malformed
  containers as validation errors with field paths, with or without the
  optional JSON Schema validator.
- Expand contract coverage for reviewed plans, input ownership, repeatable
  preparation, unsupported operations, removals and connection cleanup.
- Refresh internal architecture and usage documentation for caller-supplied
  schemas and the extracted server application. Annotate conversion tables and
  capabilities, and include the development typing dependencies needed for a
  clean mypy run without suppressing import diagnostics.

## [0.2.0] — 2026-10-12

- Move the Kajenn HTTP/MCP application to the separate
  `asqueel-dbmanager` distribution. The `app` extra and
  `asqueel_migration.app.EditorApp` are removed; Python migration and XML
  service operations remain in this package.
- Accept normalized JSON documents or dictionaries as `SqlMigrator(...,
  structure=...)`; isolate caller data and repeat dialect filtering from an
  independent source snapshot. Legacy `ormStructure` assignment also copies
  input; changing its working dictionary does not change the source snapshot.
- Add transport-independent `plan_migration` and `apply_migration`, with
  reviewed-plan validation, unsupported-operation rejection and convergence
  verification. Plan identifiers detect drift; they do not lock external DDL.

- Quote identifiers consistently in migration DDL, introspection and conversion
  backup commands, including names containing double quotes. Primary-key columns,
  primary-key constraint names and PostgreSQL extension names are now quoted in
  generated SQL. SQLite schema attachment also handles quoted aliases and paths
  containing apostrophes (#16).

## [0.1.2]

- Rename the distribution, Python package and CLI to Asqueel Migration.
- Retain all fixes from 0.1.1; prepare GitHub Trusted Publishing for the new name.

## [0.1.1] — 2026-09-29

- Preserve added and changed columns before primary-key rebuilds, retaining
  dialect-specific SQL assembly (#10, #12; legacy genropy/genropy#1194).
- Normalize legacy varchar min:max sizes in JSON and XML producers so
  repeated schema comparisons converge after migration (#11, #13).
- Align regression coverage with legacy develop, including varchar widening
  on primary-key columns, and document intentional test exclusions.

## [0.1.0] — 2026-09-29

First public Alpha release.

- Compare normalized database schemas and generate additive migrations for
  PostgreSQL, SQLite, MySQL and SQL Server, with JSON and XML producers.
- Apply DDL atomically where supported; MySQL reports best-effort execution.
- Preserve authored index names and PostgreSQL descending column order.
  Quote and escape index identifiers and handle schema-aware index rebuilds
  and dialect-specific renames (issues #8 and #9).
- Offer an optional localhost-only HTTP/MCP editor built on Kajenn 0.1.
  Applying migrations remains REST-only.

The API is still evolving. Renames are not inferred and database-only objects
are retained by default. See the producer guide for dialect limitations.
