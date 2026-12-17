# Known limits

These limits apply to the current development branch; the capability matrix
marks features not yet released in 0.2.1.

## Additive comparison, removals and renames

The engine checks whether the database can host the model. Extra database
objects remain. `allow_removals=True` drops the tables, columns, indexes and
foreign keys that the model does not have. It does not drop schemas,
constraints or extensions. No drop uses CASCADE: a drop that a dependency
blocks fails and rolls back on the atomic dialects.

- Foreign keys are dropped first, then columns and indexes, then tables.
- A removed table is dropped after the removed tables that reference it.
- MySQL keeps the index that it created for a foreign key. The migration
  drops that index with the foreign key.
- SQLite and DuckDB cannot drop a foreign key. The removal is skipped as
  `drop_constraint`. A removed table that a kept table references is
  skipped too.
- DuckDB drops the sequence of a `serial` column after its table.
- A `<column>_bck` column of a conversion backup is never dropped.
Table and column renames are not inferred: a new name is treated as an addition,
and opting into removals can lose data. Index/constraint names are normally
ignored when structural identity matches. Use a deliberate external migration
for renames and unsupported schema transformations.

## Execution and concurrency

Database creation is separate from the target DDL transaction. PostgreSQL,
SQLite and SQL Server roll back the target DDL unit on failure; a newly created
database/file can remain. MySQL DDL can commit implicitly and reports best-effort
execution. Back up data and review destructive conversions before applying.

A `plan_id` detects drift between review and execution, but does not lock other
DDL writers. Coordinate migrations at the application/deployment level. The
post-apply `verified` flag reports convergence, not a rollback if verification
finds residual changes. Replan and review before retrying after a failure.

## SQLite

`main` uses the configured database file. Other schemas use sibling files
`<schema>.db`, as GenroPy legacy; there is no `main.db`. A missing folder of
the main file is created with the database. The 0.2 layout `<stem>_<schema>.db`
is not read. Temporary/in-memory layouts are not part of the file-based facade contract.

SQLite 3.37+ supports conversions among text (T/A/C), integer (I/L), real (R)
and numeric (N) on ordinary non-primary-key columns. Planning checks each stored
value. Applying rebuilds the table with short statements under a write lock:
copy the rows, drop and create the table with the new declared types, insert
the rows, restore `sqlite_sequence`, indexes and triggers. It verifies the row
count, the lost values, the backup copies and the foreign keys before commit. A failure rolls back the whole DDL unit. For example, converting
`'0042'` to INTEGER would discard its spelling and blocks the plan by default.
A value is lost when the inverse conversion does not give back the original value.
Pass `force=True` to both plan and apply to accept the loss: each lost value
becomes NULL. Pass `backup=True` to also keep every original value in
`<column>_bck` when at least one row fails. A lost value is never rounded.
A NOT NULL destination or a backup name collision blocks the operation.
The backup keeps its original SQLite type and remains protected from automatic
column removal. Temporary storage scales with table size. Tables without
an accessible rowid, generated columns, SQL comments in the definition and
temporary triggers on the table require an explicit migration.

New tables can declare same-schema foreign keys and composite UNIQUE constraints
in the development branch. Additions or changes to those constraints on existing
tables still require an explicit constraint migration; this
includes changing the deferral of an existing foreign key. CHECK and cross-file
foreign keys remain unsupported. Do not
suppress skipped-operation errors to create an unconstrained schema.

SQLite PRAGMAs do not expose FK names or deferral clauses. The reader represents
FK columns, target and actions, with structural names, and recovers deferral
from the stored `CREATE TABLE` text. Standalone unique indexes also have
limited introspection fidelity; prefer declared UNIQUE constraints for uniqueness.
Declared type mapping is not a full SQLite affinity equivalence system. New
columns use the GenroPy legacy names (`character varying`, `character`,
`timestamp`); the 0.2 names (`varchar`, `char`, `timestamp without time zone`)
are read as the same dtypes. Legacy `TIMESTAMP` is recognized as `DH`; this does not imply arbitrary type aliases are
interchangeable. SQLite integer primary keys should use `I`, not `serial`.

## DuckDB

DuckDB refuses most `ALTER TABLE` operations on a table with an index, and on a
table that a foreign key references. A nullable `ADD COLUMN` works on both; a
`NOT NULL` column with a default fails on a referenced table at apply and rolls
back. Type changes in these cases are skipped before the plan. DuckDB has no `ADD FOREIGN KEY`
and no `DROP CONSTRAINT`: foreign keys and UNIQUE constraints exist only from
table creation. When a change is not supported, create the table again.

## PostgreSQL type and size conversions

Planning counts the values that a dtype or size change would lose. A value is
lost when the inverse conversion does not give back the original value:
`'0042'` to integer, `42.50` to `numeric(10,0)` and `'abcdef'` to
`varchar(3)` each lose a value. A change without lost values runs in every
mode. Lost values block the default mode. `force=True` sets each lost value to
NULL. `backup=True` also keeps the original values, with their type, in
`<column>_bck`, marked with the comment `asqueel:conversion-backup`. A NOT NULL
column or a used backup name blocks the change. Text to timestamp counts a
non-canonical spelling, such as `'2024-01-01'`, as a loss.

## Numeric columns without size

`N` is a Python `Decimal` and a value is never rounded. PostgreSQL and SQLite
keep a bare `numeric`. MySQL `decimal`, SQL Server `numeric` and DuckDB
`DECIMAL` without size round (to `(10,0)`, `(18,0)` and `(18,3)`). On these
three dialects an `N` without size is `numeric(38,10)`: 28 integer digits and
10 decimals. 38 is the maximum precision of SQL Server and DuckDB. An existing
MySQL or SQL Server column created without size reads as `(10,0)` or `(18,0)`.
The next migration widens it to `(38,10)` under the loss rule, without loss.

## MySQL and SQL Server type and size conversions

MySQL and SQL Server follow the same loss rule as PostgreSQL, SQLite and
DuckDB. They have no `ALTER ... USING`, so the migration uses these steps:

1. Count the lost values when the plan is made.
2. With `backup=True`, add `<column>_bck` with the original type and copy the values.
3. Check that the lost values are still the planned count. A different count stops the migration.
4. Set the lost values to NULL.
5. Change the type in place, with the nullability and the default of the column.

- MySQL converts with `CAST` and SQL Server with `TRY_CAST`. Text compares as
  bytes: case and trailing spaces count.
- An integer target also checks its range on MySQL.
- SQL Server has no conversion between date and time, and none between a
  temporal and a numeric dtype.
- SQL Server cannot change the type of a column that an index, a foreign key or
  a CHECK constraint uses. The change is skipped as `alter_column_type`. A
  longer text column is the exception.
- Neither dialect stores the backup marker comment. A `<column>_bck` column is
  kept by `allow_removals` while the table has `<column>`.
- MySQL commits each DDL statement: the migration is not atomic. The check of
  step 3 runs before any value changes. A failure in step 4 or 5 is not rolled
  back. With `backup=True`, `<column>_bck` then has the original values. The plan
  shows a warning for each such conversion.

## PostgreSQL SERIAL4 and SERIAL8

`dtype="serial"` continues to mean BIGSERIAL/SERIAL8. The development branch
adds `dtype="serial4"` for PostgreSQL's 32-bit integer with a sequence-backed
default. New tables create SERIAL4 keys; existing integer columns with a
`nextval(...)` default are read as `serial4`. Planning/applying the matching
model preserves values, sequence ownership/name/options/current position,
defaults and dependent constraints without DDL.

Legacy `I` declarations can still adopt existing SERIAL4 columns without changing
them. An `I` declaration on a fresh database remains a plain integer without
auto-generation. A plain integer without a sequence default is not SERIAL4.
The new declaration is PostgreSQL-only and cannot override `size` or `sqldefault`.
This feature is unreleased after 0.2.1 and requires the coordinated Asqueel grammar
update when used through `AsqueelDb`.

Automatic conversions to/from `serial4` are rejected, including empty columns
and `force`/`backup` modes; adopting SERIAL4 as `I` is the compatibility exception.
The separate [issue #27](https://github.com/asqueel-org/asqueel-migration/issues/27)
tracks the explicit SERIAL4-to-SERIAL8 upgrade preserving sequences and
constraints. Changing the declaration to `serial` is not an upgrade procedure.

## PostgreSQL initial public schema

Creating a missing database whose desired model includes `public` can attempt
`CREATE SCHEMA public` after PostgreSQL already created it. Pre-create the target
database before planning, or use a dedicated application schema. This is an
existing engine limitation, not addressed by the SQLite changes.

## Other contract boundaries

PostgreSQL supports ordinary SQL and PL/pgSQL functions with string bodies
and BEFORE/AFTER user triggers for rows and statements. Functions with SET
options, STRICT, LEAKPROOF, parallel safety or nondefault cost/row estimates
are excluded from introspection. Declaring a conflicting signature will fail
at creation instead of replacing its special settings. SQL-standard
BEGIN ATOMIC bodies, extension members, internal and constraint triggers,
transition tables, UPDATE OF lists and partition trigger clones are excluded.
Use canonical PostgreSQL spellings to avoid repeated changes.

Views, procedures, custom types and standalone sequences remain
design proposals. Event trigger creation is not implemented even though the
structure can represent it. The CLI drives PostgreSQL through `SqlMigrator` and
does not yet accept a reviewed `plan_id`; use `plan_migration`/`apply_migration`
for strict unsupported-operation rejection. XML parsing does not execute XSD
validation automatically. The HTTP/MCP server is in Asqueel DB Manager.
