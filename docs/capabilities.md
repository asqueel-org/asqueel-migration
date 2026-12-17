# Dialect capabilities

This page describes the current development branch. The SQLite `main`, legacy
`TIMESTAMP`, fresh-table foreign key, composite UNIQUE and PostgreSQL `serial4`
features are **unreleased**;
0.2.1 does not include them. See the changelog before adopting these features.

The tables describe the migration engine, not everything the database itself
supports. **I** = introspect, **C** = create, **A** = alter an existing object,
**D** = remove a database-only object from the desired model. A dash means no
implemented migration path. Every removal (**D**) requires
`allow_removals=True`. Schemas, constraints and extensions are never removed.

## PostgreSQL

| Entity | I | C | A | D |
| --- | --- | --- | --- | --- |
| Database | Existence | Yes | — | — |
| Schema | Yes | Yes | — | — |
| Table | Yes | Yes | Columns, PK, constraints, indexes, comments | Opt-in |
| Column | Yes | Yes | Type/size, default, nullability, uniqueness, comment | Opt-in |
| Primary key | Yes | Yes | Rebuild | — |
| Foreign key | Yes | Yes | Rebuild | Opt-in |
| UNIQUE / CHECK | Yes | Yes | Rebuild | — |
| Index | Yes | Yes | Rename or rebuild | Opt-in |
| Extension | Yes | Yes | — | — |
| Table/column comment | Yes | Yes | Replace | — |
| Event trigger | Yes | — | — | — |
| SQL and PL/pgSQL functions | Yes | Yes | ALTER or replace | Opt-in |
| Table trigger | Yes | Yes | Rebuild | Opt-in |
| View, procedure, custom type, standalone sequence | — | — | — | — |

Per-key index operator classes are under development in #50 and are absent from 0.5.1.

Foreign key deferral and index method, predicate, tablespace and storage options
are represented. Type conversion depends on the conversion matrix and existing
data. A value is lost when the inverse conversion does not give back the
original value. Lost values block the default mode. `force` sets them to NULL;
`backup` also keeps the originals in `<column>_bck`. `serial` means 64-bit BIGSERIAL; `serial4` declares 32-bit sequence-backed keys.
See [serial widths and conversion limits](known_limits.md).

## SQLite

| Entity | I | C | A | D |
| --- | --- | --- | --- | --- |
| Database | File existence | File creation | — | — |
| Schema | `main` or attached file | `main` already exists; other schemas attach files | — | — |
| Table | Yes | Yes | Add columns/indexes; selected index rebuilds | Opt-in, not when a kept table references it |
| Column | Declared types, defaults, nullability | Yes | Add; lossless text/numeric type changes on ordinary columns | Opt-in, subject to SQLite restrictions |
| Primary key | Yes | With table | — | — |
| Foreign key | Yes | With table, same schema | — | — |
| Composite UNIQUE | Yes | With table | — | — |
| Single-column UNIQUE | Yes | With table/column | Adding/removing uniqueness on an existing column unsupported | — |
| CHECK | — | — | — | — |
| Index | Columns and predicate; unique-index fidelity limited | Yes, including partial indexes | Rebuild; unique-index fidelity limited | Opt-in |
| Comments, extensions, event triggers, extended entities | — | — | — | — |

Foreign keys are inline in `CREATE TABLE`, enforced on connections opened by
this library, and read through `PRAGMA foreign_key_list`. UPDATE/DELETE actions
and composite references round-trip. Cross-attached-file foreign keys
are rejected by reviewed apply. `DEFERRABLE` and `INITIALLY DEFERRED` are
created with the table and read back from the stored `CREATE TABLE` text. Constraint names are
not recovered by SQLite PRAGMAs; use the default `ignore_constraint_name=True`.
A transactional table rebuild implements lossless column type conversion. `TIMESTAMP` maps to `DH` without
rewriting a legacy column. Use dtype `I` for SQLite integer primary keys.

## DuckDB

DuckDB is used mainly for local analysis. A table can be created again when a
change is not supported, so the migration covers creation and additive changes.

| Entity | I | C | A | D |
| --- | --- | --- | --- | --- |
| Database | File existence | File creation | — | — |
| Schema | Yes | Yes | — | — |
| Table | Yes | Yes | Add columns/indexes, comments | Opt-in, not when a kept table references it |
| Column | Type, default, nullability, comment | Yes | Add; type change with the loss rule | Opt-in |
| Primary key | Yes | With table | — | — |
| Foreign key | Yes, same schema | With table, same schema | — | — |
| UNIQUE | Yes | With table | — | — |
| Index | Yes | Yes | — | Opt-in |

All text dtypes are `VARCHAR` without length: the desired structure compares
them as `T` without size. An unsized `N` is `DECIMAL(38,10)`. `serial` is
`BIGINT` with the default `nextval('<schema>.<table>_<column>_seq')`. The
migration creates the sequence before the column and drops it after the
column or the table. Generated
columns, CHECK constraints and foreign key actions other than `NO ACTION`
are refused. A type change follows the conversion loss rule with
`TRY_CAST`. It is skipped as `alter_column_type` when the table has an index,
when the column is part of a PRIMARY KEY or UNIQUE constraint, or when a
foreign key references the table: DuckDB refuses these changes.

## MySQL and SQL Server

| Entity | MySQL I / C / A / D | SQL Server I / C / A / D |
| --- | --- | --- |
| Database/schema | Yes / Yes / — / — | Yes / Yes / — / — |
| Table | Yes / Yes / columns and constraints / opt-in | Yes / Yes / columns and constraints / opt-in |
| Column | Yes / Yes / type, default, nullability, uniqueness / opt-in | Yes / Yes / type, default, nullability, uniqueness / opt-in |
| Primary key | Yes / Yes / rebuild / — | Yes / Yes / rebuild / — |
| Foreign key | Yes / Yes / rebuild / opt-in | Yes / Yes / rebuild / opt-in |
| UNIQUE / CHECK | Yes / Yes / rebuild / — | Yes / Yes / rebuild / — |
| Index | Yes / Yes / rename or rebuild / opt-in | Yes / Yes / rename or rebuild / opt-in |
| Comments, extensions, event triggers, extended entities | — / — / — / — | — / — / — / — |

Both dialects reject requested FK deferral and unsupported index options. SQL
Server supports filtered indexes; MySQL does not. A dtype change and a size
reduction follow the conversion loss rule, as on PostgreSQL: see
[MySQL and SQL Server type and size conversions](known_limits.md). A pair
without a conversion, such as `I` to `D` on SQL Server, is dropped and added
again when the column is empty, and skipped as `alter_column_type` when it is
populated. The readers also map types that
other tools create: MySQL `smallint`, `mediumint`, `tinytext`, `binary`,
`varbinary`, `tinyblob`, `mediumblob`; SQL Server `varchar`, `char`,
`smallint`, `tinyint`, `real`, `datetime`, `smalldatetime`, `binary`, `image`.
The CI integration suites exercise both backends; they are not SQLite substitutes.

## Interpreting a plan

`empty` means no SQL was generated and no generated expression changed (a
changed generated expression plans no SQL: it is skipped as
`alter_generated_expression` and needs an explicit migration). Inspect `skipped_changes` for structured
omissions (`capability`, `context`, `warning`); legacy `skipped` remains a list of
warning strings. `apply_migration` refuses any recorded unsupported change before
DDL. Database-only objects retained by the additive contract are not omissions.
See [known limits](known_limits.md) and [test setup](maintenance.md).
