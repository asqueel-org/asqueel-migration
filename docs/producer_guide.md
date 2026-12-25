# Producer Guide — describing your database

**Library**: {sub-ref}`release` · **Structure contract**: `format_version = "1.0"`

asqueel-migration is ORM-agnostic: it never reads your model. You
describe the desired database in one of three input formats, the
library compares it against the live database and generates (or
applies) the realignment SQL.

The three doors, from the friendliest to the most technical:

1. **Human JSON** — a readable JSON document with names and lists
   (no hashes). Compiled by `JsonStructureProducer`.
2. **XML** — the same information in XML, described by the packaged
   XSD (`sql_model-1.0.xsd`); ideal for editors and GUIs. Compiled by
   `XmlStructureProducer`.
3. **Normalized JSON** — the internal contract itself, built with the
   `new_*_item` factories. For producers that need full control
   (e.g. an ORM extractor).

The two external formats are equivalent: the same model expressed in
human JSON or XML compiles to the identical internal structure. Both
compilers are thin front-ends over the same factories, so every
normalization rule below applies to both.

## Compatibility is additive

The migration check answers a compatibility question: **can this database host
the application without further additive changes?** It does not certify that
the live database and the model are structurally identical.

Objects that exist only in the database are therefore compatible and are
preserved by default. A successful check may coexist with legacy tables,
columns, indexes or constraints that the application model does not mention.
The model's root database name is descriptive metadata; the connection selects
the actual target database.

Renames are not inferred. Without an explicit rename syntax, a producer must
not expect a remove/add pair to be interpreted as a rename. Likewise, no DROP
is implied by the compatibility check.

## 1. End-to-end quickstart (human JSON)

```python
from asqueel_migration import (
    JsonStructureProducer, PgDatabase, migration_plan, migrate,
)

model = {
    "db": "mydb",
    "schemas": [
        {
            "name": "library",
            "tables": [
                {
                    "name": "author", "pkey": "id",
                    "columns": [
                        {"name": "id", "dtype": "serial"},
                        {"name": "name", "dtype": "A", "size": "0:120",
                         "notnull": True},
                    ],
                },
                {
                    "name": "recipe", "pkey": "id",
                    "columns": [
                        {"name": "id", "dtype": "serial"},
                        {"name": "title", "dtype": "A", "size": "0:80",
                         "notnull": True},
                        {"name": "author_id", "dtype": "L"},
                    ],
                    "relations": [
                        {"columns": ["author_id"],
                         "related_schema": "library",
                         "related_table": "author",
                         "related_columns": ["id"],
                         "on_delete": "CASCADE"},
                    ],
                    "indexes": [{"columns": ["title"]}],
                },
            ],
        },
    ],
}

structure = JsonStructureProducer(model).get_json_struct()

db = PgDatabase({"dbname": "mydb", "host": "localhost"},
                application_schemas=["library"])
try:
    plan = migration_plan(db, structure)
    print(plan["sql"])
    print(plan["warnings"])
    print(plan["plan_id"])           # retain the identifier of the reviewed plan

    # Only after reviewing the SQL and warnings:
    # result = migrate(db, structure, expected_plan=plan)
    # print(result["verified"], result["remaining"])
finally:
    db.closeConnection()
```

`JsonStructureProducer` also accepts a JSON string or a file
(`JsonStructureProducer.from_file(path)`). Compile the human JSON before
passing it to the migration API. `migration_plan` and `migrate` accept
**normalized** dictionaries or serialized normalized JSON, not the human
JSON format. These functions validate and copy their input. Missing input
(`None`) is rejected before database access.

The example uses a dedicated `library` schema and can create a missing database.
If you target PostgreSQL's `public` schema, create the database before planning:
PostgreSQL creates `public` automatically, while the current new-database path
would also attempt to create it.

Install `asqueel-migration[postgresql]` for this example. The library also
provides `SqliteDatabase`, `MysqlDatabase` and `MssqlDatabase`; MySQL and SQL
Server need their respective driver extras, while SQLite uses the Python
standard library. Models must fit the target dialect: for example, SQLite
models use `I` for integer primary keys rather than PostgreSQL's `serial`,
and unsupported features are reported in the plan.

`StructureValidator().validate()` remains available for explicit validation.
It checks structural and semantic rules, plus the packaged JSON Schema when
the optional `validation` extra is installed. Malformed containers raise
`SqlValidationError` with field paths even without that extra.

### Run immediately or require a reviewed plan (0.6.1)

For an immediate migration, call `result = db.migrate(structure)` or use the
equivalent function `migrate(db, structure)` from `asqueel_migration`.
The database facade needs the normalized structure on each call.

When approval is required, keep the plan and pass it back with the same
structure and options:

```python
plan = db.migrationPlan(structure)
# Review the SQL and warnings before running the next line.
result = db.migrate(structure, expected_plan=plan)
```

`db.migrationPlan(structure)` calls `migration_plan(db, structure)`. This
structural preview uses the catalog and does not scan application rows for
conversions. Its SQL assumes no losses. A backup column or a refusal may
appear only when data is checked. Never run the preview SQL as a script.

To review the impact of conversions, request an analysis:

```python
plan = db.migrationPlan(structure, analyze=True, backup=True)
print(plan.get("conversions", {}))
# After review, keep the same options and pass the full plan.
result = db.migrate(structure, expected_plan=plan, backup=True)
```

The structural `plan_id` is the same with and without analysis. Passing the
full analyzed plan also checks `analysis_id` against current counts and the
resolved plan. Counts cannot identify changes to individual rows that leave
the totals unchanged. Passing only `plan_id` requests structural review only.
The engine always generates its own SQL. A mismatch raises
`StaleMigrationPlan` before execution. Omitting `expected_plan` or passing
`None` selects immediate execution.

Each call validates its input once. An empty, supported plan with default
options needs one catalog read. After DDL, the service reads the catalog
again and compares it with the validated snapshot.

#### Conversion checks at execution

A conversion analysis is optional. Execution always checks the current data.
The engine combines loss and null counts for all checked columns in a table
into one aggregate query. An empty table yields zero counts without evaluating
casts. Lossy conversions can require additional checks during DDL.

PostgreSQL locks the affected tables in schema and table name order with
`ACCESS EXCLUSIVE` before the grouped checks. The checks, catalog recheck and
DDL use one connection and transaction. Reads and writes on locked tables
wait until commit or rollback. Other DDL still takes its normal database
locks. A structural preview holds no such reservation between calls.
SQLite uses its database-wide `BEGIN IMMEDIATE` write reservation during
rebuilds. MySQL, SQL Server and DuckDB retain their dialect-specific
execution safeguards and do not provide this PostgreSQL locking guarantee.

#### Deprecated entry points

`plan_migration` retains eager data checks and `apply_migration` requires
the previous identifier. Both issue `DeprecationWarning`. To migrate callers
that need preflight loss information, use `migration_plan(..., analyze=True)`
and pass its full result to `migrate`. Otherwise use the structural preview
or call `migrate` directly.

### Review a plan, then apply that plan

A plan contains:

| Field | Meaning |
| --- | --- |
| `plan_id` | Fingerprint of the inspected destination, current and desired structures, generated SQL, warnings, removal policy and options |
| `sql` | Proposed SQL, provisional until conversion analysis |
| `conversions` | When present, affected columns per table with source and target types. Analysis adds table `rows` and per-column `incompatible` and `nulls` |
| `analysis_id` | Fingerprint of the resolved plan and counts when conversions were analyzed |
| `warnings` | Diagnostics, including features the target cannot represent |
| `skipped` | Unsupported features or operations omitted from the plan (legacy strings) |
| `skipped_changes` | Structured omissions: `capability`, `context`, `warning` |
| `empty` | No SQL is planned and no generated expression changed; check `skipped` as well |

Both functions accept the `SqlMigrator` options `force`, `backup` and
`ignore_constraint_name` (default `True`). A conversion without lost values runs
in every mode. A value is lost when the inverse conversion does not give back the
original value: `'0042'` to integer and `42.50` to integer both lose a value.
Lost values block the plan by default. `force` sets each lost value to NULL.
`backup` implies `force` and also keeps the original values, with their type, in
`<column>_bck`. The backup column exists only when a value is lost. Pass the same
options to `migrate` as to the reviewed plan. Its result adds `backups`,
the report of `verifyConversionBackups()`: one entry per backup column created.

`database_for(implementation, connection_params, application_schemas=...)`
returns the facade of a GenroPy implementation name (`postgres`, `postgres3`,
`sqlite`, `mysql`, `mssql`). `SqliteDatabase(..., connection=conn)` (or
`database_for('sqlite', ..., connection=conn)`) migrates through a caller's
sqlite3 connection with its schemas already attached, and never closes it.

Keep the `plan_id` together with the desired document and removal policy that
were reviewed. The database facade can be closed after planning and recreated
with the same connection and schema settings for application.
`migrate(db, structure, expected_plan=reviewed_plan_id)` prepares a new
plan against the live database and compares its fingerprint with that identifier:

- `StaleMigrationPlan` means the identifier is missing or the plan changed.
  Inspect a new plan before retrying; do not silently replace the reviewed ID.
- `UnsupportedMigration` means `skipped` is nonempty. No migration DDL is
  executed, even if part of the proposed SQL is supported. Adjust the desired
  model or target capabilities before planning again.
- On success, `execution` reports the execution mode and completed phases;
  `remaining` contains a fresh post-DDL plan. If no phase ran, the service can
  return a copy of the current empty plan. `verified` is true only when
  that residual plan has no SQL and no skipped operations.

`verified=False` does not undo executed statements. An error during post-apply
introspection likewise does not imply rollback of the preceding execution.
The identifier detects changes before execution; it is not a lock and cannot
prevent concurrent external DDL between inspection and execution.

The default `allow_removals=False` preserves database-only objects. Set
`allow_removals=True` for **both** planning and application to enable implemented
removal operations: tables, columns, indexes and foreign keys that the model
does not have. It does not enable inference of renames.

### Connection ownership

The caller owns database facades passed to `migration_plan`, `migrate`
and `SqlMigrator`. Always close them in `finally`, including when planning,
validation, execution or verification raises an error, as in the quickstart.
The functions in `editor_service` instead receive connection parameters, create
their own facades and close them on both success and failure.

### Applying safely and recovering from errors

The underlying `SqlMigrator.applyChanges()` uses one transaction for the
complete DDL unit on PostgreSQL, SQLite and SQL Server. MySQL is explicitly best-effort because DDL
statements can cause implicit commits. The service returns these details in
`result["execution"]`: `atomic`, `best_effort` and `phases_applied`.
Non-atomic execution also adds a warning to `result["warnings"]`.

`CREATE DATABASE`, when required, is executed separately through the manager
connection. It therefore remains present if the following DDL unit fails.

At the first failure execution terminates with `MigrationExecutionError`:

```python
from asqueel_migration import MigrationExecutionError

# Reopen the target and use the identifier retained after review.
reviewed_plan_id = plan["plan_id"]
db = PgDatabase({"dbname": "mydb", "host": "localhost"},
                application_schemas=["library"])
try:
    result = migrate(db, structure, expected_plan=reviewed_plan_id)
except MigrationExecutionError as error:
    print(error.phase)
    print(error.rolled_back)
    print(error.partial_state_possible)
    raise
finally:
    db.closeConnection()
```

There is no automatic retry or reanalysis in the failing invocation. After
fixing the cause, call `migration_plan` again, review the residual SQL and use
that new identifier for application. A new plan introspects the actual
database state and shows only the residual additive discrepancy. This is also
the recovery path for MySQL: statements committed before the error are seen as
already present, and the remaining changes are proposed. The migrator does not
infer renames and does not remove extra database objects by default.

| Dialect | Execution guarantee |
| --- | --- |
| PostgreSQL | Transactional generated DDL; rollback on failure |
| SQLite | Transactional on one attached connection; rollback on execution failure. Atomic recovery from a process/host crash across multiple attached files depends on journal configuration |
| SQL Server | Transactional DDL generated by the library; rollback on failure |
| MySQL | Best-effort with warning; partial committed state is possible |

### Server and authored SQL

Since 0.2, HTTP, OpenAPI, MCP, background tasks and backup/restore belong to the
separate [asqueel-dbmanager](https://github.com/asqueel-org/asqueel-dbmanager)
application. The migration library has no bundled server or `[app]` extra.
See the manager's documentation for its deployment and access policies.
The engine continues to support Python 3.10 and newer.

Model fields such as `sql_type`, `sqldefault`, `extra_sql` and CHECK clauses
contain intentional native SQL. Treat model documents as trusted authored
input; identifier quoting and structure validation do not sandbox expressions.

## 2. The human JSON format

Top level:

```text
{
  "db": "<database name>",
  "schemas":        [ {"name": "...", "tables": [ ... ]} ],
  "extensions":     [ "unaccent" ],
  "event_triggers": [ {"name": "audit_ddl",
                       "attributes": {"event": "ddl_command_end"}} ]
}
```

`extensions` and `event_triggers` are optional (PostgreSQL-oriented).

### PostgreSQL functions and table triggers

Functions belong to a schema. A trigger belongs to a table and names the
function to call. The following human JSON uppercases a title before writing it.

```json
{
  "db": "library",
  "schemas": [{
    "name": "app",
    "functions": [{
      "name": "normalize_title",
      "language": "plpgsql",
      "return_type": "trigger",
      "body": "BEGIN NEW.title := upper(NEW.title); RETURN NEW; END;"
    }],
    "tables": [{
      "name": "book",
      "columns": [{"name": "title", "dtype": "T"}],
      "triggers": [{
        "name": "set_title",
        "timing": "BEFORE",
        "events": ["INSERT", "UPDATE"],
        "for_each": "ROW",
        "function_name": "normalize_title"
      }]
    }]
  }]
}
```

The Python factories are `new_function_item(schema, name, attributes)`
and `new_trigger_item(schema, table, name, attributes, on_change_sql=...)`.
Use their `entity_name` as the dictionary key. XML uses schema-level
`<function>` with body text and table-level `<trigger>` with space-separated
events, optional `<argument>` children and an optional `<on_change_sql>`.

- Use PostgreSQL spelling for types and expressions. For an overload such as
  `f(integer)`, set `arguments` to `integer`. For named parameters, supply
  both `arguments` (such as `x integer`) and `identity_arguments` (such as
  `integer`). The latter is the comma-separated input type list printed by
  `oidvectortypes`. The trigger function must take no formal parameters and
  return `trigger`. Trigger arguments are strings available through TG_ARGV.
- Defaults are PL/pgSQL, VOLATILE, SECURITY INVOKER, AFTER ROW and the table's
  schema for the target function. Set `function_schema` for another schema.
  Valid events are INSERT, UPDATE, DELETE and statement-level TRUNCATE.
  Use `condition` for a WHEN expression in PostgreSQL's pretty-printed form.
  Enabled modes are O (origin), D (disabled), A (always) and R (replica).
- The plan creates functions after tables and foreign keys, then installs
  triggers. Function bodies are compared verbatim. Changes to volatility or
  security alone use ALTER FUNCTION. A return type change requires explicit
  removal permission. Trigger changes use DROP and CREATE in one transaction.
  A trigger's optional `on_change_sql` runs after installation or a change
  to its function, in the same transaction. Changing this SQL alone does
  not schedule a data migration. Review trusted SQL before applying a plan.
- Omitted collections leave existing objects alone. An explicit empty collection
  requests removal with `allow_removals=True`. The optional database-level
  `program_prefix` scopes both functions and triggers to a reserved name prefix
  across the declared schemas and tables, including omitted collections.
  Drops never use CASCADE. Check the entire removal plan before applying.
- These objects require PostgreSQL. Unsupported dialects report skipped
  capabilities. See [known limits](known_limits.md) for object coverage.

### Table

```text
{
  "name": "recipe",
  "pkey": "id",                  // comma-joined for composite: "a,b"
  "comment": "Recipes",
  "columns":     [ ... ],
  "relations":   [ ... ],        // foreign keys
  "constraints": [ ... ],        // UNIQUE / CHECK
  "indexes":     [ ... ]
}
```

Primary-key handling is automatic: every `pkey` column becomes
`notnull` (`'_auto_'`), and a single-column PK drops a redundant
`unique` on that column.

### Column

```json
{"name": "title", "dtype": "A", "size": "0:80", "notnull": true}
```

Accepted attributes: `dtype`, `size`, `notnull`, `sqldefault`,
`unique`, `sql_type`, `extra_sql`, `generated_expression`, `comment`.
Anything else is ignored. `sql_type` is the native-type escape hatch
(emitted verbatim in the DDL).

If `dtype` is missing: `'A'` when a `size` is present, `'T'`
otherwise.

### Relation (foreign key)

```json
{"columns": ["author_id"],
 "related_schema": "library", "related_table": "author",
 "related_columns": ["id"],
 "on_delete": "CASCADE",              // optional; never emit NO ACTION
 "name": "fk_recipe_author"}          // optional readable name
```

`columns` and `related_columns` are lists — a multi-column FK is just
a longer list (positional pairing). Optional flags: `on_update`,
`deferrable`, `initially_deferred` (emit only when true).

### Constraint

```json
{"type": "UNIQUE", "columns": ["title", "author_id"], "name": "uq_t_a"}
{"type": "CHECK", "name": "ck_recipe_title",
 "check_clause": "(char_length(title) > 0)"}
```

`name` is optional for UNIQUE, **required** for CHECK. Write the CHECK
clause as PostgreSQL prints it (outer parentheses, explicit casts) so
it compares clean against introspection. Single-column uniqueness is
the column attribute `unique`, not a constraint.

### Index

Index names are physical identifiers, not SQL fragments: supply them unquoted.
Writers quote and escape them, preserving case, punctuation and embedded quotes.
The normalized entity key remains the structural hash. PostgreSQL and SQLite
preserve the physical name and each column's descending order on introspection.
Index rebuilds target the existing physical name in its schema/table namespace;
`ignore_constraint_name=True` retains that name even if the producer supplies
another. With `ignore_constraint_name=False`, a name-only change uses native
rename in PostgreSQL/MySQL and a drop/create in SQLite/SQL Server. An index
removed from the model is dropped only with `allow_removals=True`.

For column uniqueness, migration follows the legacy rule: an existing
non-partial UNIQUE index on one plain, non-primary-key column enforces the
same `unique: true` as a UNIQUE constraint. When neither column uniqueness nor
an explicit UNIQUE index is requested, migration drops **all** constraints and
indexes enforcing that column's uniqueness, using their actual catalog
names and schema-qualified index names. Partial, expression and multi-column
indexes are not classified as column uniqueness. An explicitly declared UNIQUE
index in the JSON remains an index, preserving its name, ordering and options;
it is not implicitly converted into a column constraint. The input JSON is
not modified during preparation.

```json
{"columns": ["title"]}                              // plain list
{"columns": {"pa": null, "created": "DESC"},        // per-column sort
 "unique": true, "method": "btree",
 "with_options": {"fillfactor": "70"},
 "where": "created > '2020-01-01'",
 "name": "idx_recent"}                              // optional name
```

`columns` is either a list (all default sort) or an ordered map
`name → null | "DESC"`. `with_options` is passed through to the
dialect writer.

#### PostgreSQL operator classes (0.6.0, #50)

Use an optional `opclasses` map alongside `columns` on an index. In the
normalized model the same map lives in `attributes.opclasses`. For example,
declare a `VEC` column with size `"1024"`, then add
one of these indexes to the table:

```json
{"name":"skill_description_hnsw", "method":"hnsw",
 "columns":["description_emb"],
 "opclasses":{"description_emb":"vector_cosine_ops"},
 "with_options":{"m":"16","ef_construction":"64"}}
```

```json
{"name":"skill_description_ivf", "method":"ivfflat",
 "columns":["description_emb"],
 "opclasses":{"description_emb":"vector_cosine_ops"},
 "with_options":{"lists":"100"}}
```

The producer chooses the method and metric. No index is inferred from `VEC`.
A map key must name an indexed column. Values are case-sensitive physical
names (`class` or `schema.class`). Each part starts with an ASCII letter or
underscore, followed by ASCII letters, digits, underscores or dollar signs,
up to 63 characters per part. Supply no quotes, parameters or SQL. PostgreSQL
checks availability and compatibility with the key type and access method.
Other backends reject a nonempty map before planning DDL.

Ordering and storage options remain independent. For instance:

```json
{"columns":{"title":null,"id":"DESC"},
 "opclasses":{"title":"pg_catalog.text_pattern_ops"}}
```

XML uses ordered children such as `<column name="title" opclass="text_pattern_ops"/>`.
Use string values for storage options for lossless XML round trips.
The reader omits implicit defaults (including IVFFlat's `vector_l2_ops`)
and qualifies non-default classes outside the search path or shadowed by
another class. The planner also accepts the matching qualified name and an
explicit matching default. Changing the effective class reports a warning and
rebuilds the index under the usual replacement rules. Review the DROP/CREATE
plan before applying it. The structural key still depends on the ordered
columns, so two indexes with the same keys cannot coexist in one model.

### Optional names

An explicit `name` on a relation / UNIQUE / index becomes the entity's
readable SQL name. Internally the entity is always keyed by a
structural hash computed from schema + table + columns — two models
that differ only in names produce the same keys, so renaming never
causes spurious diffs (`SqlMigrator` ignores name differences by
default, `ignore_constraint_name=True`).

## 3. The XML format

The same model, following the packaged XSD (`src/asqueel_migration/schemas/
sql_model-1.0.xsd`, namespace `urn:genro:sql-model:1.0`):

```xml
<?xml version="1.0" encoding="UTF-8"?>
<db xmlns="urn:genro:sql-model:1.0" name="mydb">
  <schema name="library">
    <table name="author" pkey="id">
      <column name="id" dtype="serial"/>
      <column name="name" dtype="A" size="0:120" notnull="true"/>
    </table>
    <table name="recipe" pkey="id">
      <column name="id" dtype="serial"/>
      <column name="title" dtype="A" size="0:80" notnull="true"/>
      <column name="author_id" dtype="L">
        <relation to="library.author.id" on_delete="CASCADE"/>
      </column>
      <index columns="title"/>
    </table>
  </schema>
</db>
```

XML-specific notes:

- `XmlStructureProducer` parses XML and checks the root element, but does not
  run XSD validation. Editors or callers can validate against the packaged XSD
  separately; the migration services validate the compiled normalized structure;
- a single-column FK nests `<relation to="schema.table.column">` inside
  its column; a multi-column FK is a table-level `<relation>` with a
  `columns` attribute and ordered `<to>` children;
- `indexed="true"` on a column is a shortcut that generates a
  single-column index;
- `<option key value>` children carry free key/value pairs (index WITH
  options, event-trigger attributes);
- compile with `XmlStructureProducer` and the flow is identical to the
  quickstart:

```python
from asqueel_migration import XmlStructureProducer

structure = XmlStructureProducer(xml_text).get_json_struct()
# or XmlStructureProducer.from_file(path)
```

The inverse, `struct_to_xml(structure)`, de-normalizes an internal
structure (e.g. introspected from a live DB) back into editable XML.

## 4. dtype reference

Closed set of normalized type codes (PostgreSQL rendering shown; each
dialect writer maps them to its native equivalents):

| dtype | SQL type (PostgreSQL) | dtype | SQL type (PostgreSQL) |
| --- | --- | --- | --- |
| `A` | character varying(size) | `L` | bigint |
| `B` | boolean | `M` | money |
| `C` | character(size) | `N` | numeric(p,s) |
| `D` | date | `O` | bytea |
| `DH` | timestamp without time zone | `R` | real |
| `DHZ` | timestamp with time zone | `T` | text |
| `DT` | interval | `TSV` | tsvector |
| `H` | time without time zone | `VEC` | vector or vector(n) |
| `HZ` | time with time zone | `X`, `Z`, `P` | text |
| `I` | integer | `jsonb` | jsonb |
| `serial` | serial8 | | |

Size conventions: `'0:80'` = varchar(80); `'10'` with a char dtype =
char(10); `'12,2'` = numeric(12,2). Both public producers normalize
legacy varchar forms such as `':80'` and `'5:80'` to `'0:80'`: the
database retains the maximum length, not an application-level minimum.
This also applies when `dtype` is inferred as `A` from `size`. Fixed-char
and numeric sizes are preserved. Producers must use the canonical form
when supplying the normalized contract directly.

Since 0.7.3 the Python engine infers the PostgreSQL `vector` extension from
`VEC` columns, including in normalized input. If needed, it activates the
extension before creating the table or adding the column. PostgreSQL must
have pgvector available and the role must have permission to activate it.
An explicit `"extensions": ["vector"]` is still valid. Removing the last
`VEC` column leaves the extension installed.

A column with
`{"name": "embedding", "dtype": "VEC", "size": "1024"}` becomes
`vector(1024)`. Omit `size` to allow different dimensions in one column.
A dimension is an exact integer from 1 to 16000. Character range notation
such as `:1024` is invalid. The reader preserves dimensions as decimal strings.

Changing a dimension requires all existing non-NULL vectors to fit it exactly.
A mismatch blocks automatic resizing even with force or backup. Regenerate
the embeddings explicitly. Removing the dimension preserves stored vectors.

## 5. What NOT to emit (attribute cleaning)

The compilers strip attributes whose value is `None`, `False`, `{}`,
`[]`, `''` or `'NO ACTION'`. The format cannot distinguish "not
specified" from "explicitly default", so **never emit default-valued
attributes**: no `notnull: false`, no `on_delete: "NO ACTION"`, no
empty strings. Emit an attribute only when it carries a non-default
value.

## 6. The normalized contract (advanced)

The compiled form — what `get_json_struct()` returns and
`StructureValidator` checks (JSON Schema:
`src/asqueel_migration/schemas/structure-1.0.json`):

- Hierarchy: `root` → `schemas` → `tables` → `columns` / `relations` /
  `constraints` / `indexes`; `extensions` and `event_triggers` at root.
  Every entity carries `entity` and `entity_name`; tables and their leaf
  entities also carry `attributes`. The root and schemas carry child containers.
- FK / UNIQUE / index dict keys and `entity_name` are the structural
  hashes `fk_*` / `cst_*` / `idx_*` (`hashed_name(schema, table,
  columns, obj_type)`). CHECK constraints are keyed by their required
  user-given name.
- `table['attributes']['pkeys']` is the comma-joined physical column
  list; pkey columns carry `notnull='_auto_'`.
- Index `columns` is an ordered map `{name: 'DESC'|None}`; the hash is
  computed on the column names only.
- An explicit readable name lives in `constraint_name` / `index_name`;
  the key stays the hash.

Producers that need full control build this form directly with the
factories exported by the package (`new_structure_root`,
`new_schema_item`, `new_table_item`, `new_column_item`,
`new_relation_item`, `new_constraint_item`, `new_index_item`,
`new_extension_item`, `new_event_trigger_item`) — the compilers
themselves provide reference implementations. A complete ORM-side
producer lives in `tests/support/orm_producer.py`.

## 7. Input ownership and repeated preparation

`SqlMigrator(db, structure=desired)` validates and copies a normalized dictionary
or JSON document. The legacy `migrator.ormStructure = desired` form also copies
its input, but preserves the producer-oriented path without automatically
validating it; use `StructureValidator().validate(desired)` explicitly there
when needed.

The private source snapshot stays intact. Each `prepareMigrationCommands()`
starts from a fresh working copy, re-reads the database, reapplies dialect
filtering and regenerates warnings and SQL. You can safely reuse the original
input across preparations or database targets without losing metadata.

```python
from asqueel_migration import SqlMigrator

# db is a caller-owned database facade; structure is normalized input.
try:
    migrator = SqlMigrator(db, structure=structure)
    migrator.prepareMigrationCommands()
    first_sql = migrator.getChanges()

    migrator.prepareMigrationCommands()  # refresh against the current database
    refreshed_sql = migrator.getChanges()
finally:
    db.closeConnection()
```

The `ormStructure` getter exposes the working copy, not the private source.
Mutating that view or the original input does not update the saved source.
To change the desired schema, reassign `ormStructure` (which clears cached
commands) or construct a new migrator. SQL and warnings repeat when the input,
settings and live database are unchanged; a database change can produce a new
plan. For a reviewed plan that must be checked before execution, use the service
functions in the quickstart.

## 8. Command-line interface

The `asqueel-migrate` CLI currently supports PostgreSQL. It reads one JSON job
from stdin containing `connection`, a **normalized** `structure`, and optional
`options` for `SqlMigrator`. For example, build `job.json` from the quickstart's
compiled structure:

```python
import json
from pathlib import Path

job = {
    "connection": {
        "dbname": "mydb", "host": "localhost",
        "application_schemas": ["library"],
    },
    "structure": structure,
    "options": {"removeDisabled": True},
}
Path("job.json").write_text(json.dumps(job), encoding="utf-8")
```

```bash
asqueel-migrate migrate < job.json          # print proposed SQL
asqueel-migrate migrate --apply < job.json  # calculate and execute SQL
asqueel-migrate check < job.json            # 0: no SQL needed; 1: SQL needed
```

Each command calculates its own migration. The CLI calls `SqlMigrator` directly
and does not accept a reviewed `plan_id` or enforce the service's
`UnsupportedMigration` check. Use `migration_plan` and `migrate` when you
need those guarantees. CLI `check` reports whether SQL was generated; it does
not certify structural equality or the absence of unsupported features.

## References

- JSON Schema (normalized contract):
  `src/asqueel_migration/schemas/structure-1.0.json`
- XSD (external XML format):
  `src/asqueel_migration/schemas/sql_model-1.0.xsd`
- Reference producers: `src/asqueel_migration/json_producer.py`,
  `src/asqueel_migration/xml_producer.py`,
  `tests/support/orm_producer.py`

## Dialect support

See the [capability matrix](capabilities.md), [known limits](known_limits.md) and
[development/release checks](maintenance.md). Use the
[stable guide](https://asqueel-migration.readthedocs.io/en/stable/producer_guide.html)
for the published release. The latest guide tracks `main`.

## PostgreSQL 32-bit generated keys

Declare `{"name": "id", "dtype": "serial4"}` on a table with `"pkey": "id"`.
The equivalent XML is `<column name="id" dtype="serial4"/>`. Both producers
emit the same normalized dtype, accepted by the JSON and XSD contracts.
Use PostgreSQL; other backends reject this declaration before connecting.

`serial4` creates integer keys with automatic sequence defaults. On an existing
SERIAL4 table the matching plan is empty, including populated tables. The legacy
`I` declaration still preserves an existing SERIAL4 column but does not request
an automatically generated key on fresh databases. `serial` retains its 64-bit
meaning. Do not change between these serial declarations to perform a width
conversion: that separate operation is not implemented. See [known limits](known_limits.md).
