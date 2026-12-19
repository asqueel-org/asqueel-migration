"""Plan SQLite column type conversions as a table rebuild made of short statements.

Planning reads the catalog of one table and counts the lost values of each
converted column. A value is lost when the inverse conversion does not give
back the original value. The rebuild keeps the stored ``CREATE TABLE`` text
and changes only the declared type of the converted columns.

Rebuild steps, all inside the DDL transaction of ``SqliteAdapter.execute``:

1. Create ``temp.__asq_verify``. Each check inserts NULL into its NOT NULL
   column when it fails, so a failed check aborts the transaction.
2. Check that foreign keys are off, that no temporary trigger watches the
   table, and that the table catalog is the same as at planning time.
3. Copy the rows and the ``sqlite_sequence`` value to temporary tables.
4. Drop the table and create it again with the new declared types.
5. Insert the rows back. A lost value becomes NULL; with backup,
   ``<column>_bck`` keeps the original value.
6. Check the row count, the count of lost values and the backup copies.
7. Restore ``sqlite_sequence``, the indexes and the triggers.
"""

from ._sql import quote_identifier

AFFINITIES = {'I': 'INTEGER', 'L': 'INTEGER', 'R': 'REAL', 'N': 'NUMERIC',
              'T': 'TEXT', 'A': 'TEXT', 'C': 'TEXT'}

BACKUP_DEFAULT = 'NULL /* asqueel:conversion-backup */'

VERIFY_TABLE = '"__asq_verify"'

# Storage classes that a value of each affinity can have after the cast.
STORAGE_CLASSES = {'TEXT': "'text'", 'INTEGER': "'integer'", 'REAL': "'real'",
                   'NUMERIC': "'integer','real'"}

ROWID_ALIASES = ('rowid', '_rowid_', 'oid')

SPACES = ' \t\r\n'


def exact_condition(value, affinity):
    """Return the SQL condition: ``value`` converts to ``affinity`` and back unchanged."""
    cast = f'CAST({value} AS {affinity})'
    return (
        f"({value} IS NULL OR (typeof({cast}) IN ({STORAGE_CLASSES[affinity]}) AND CASE typeof({value})"
        f" WHEN 'text' THEN (+{value} COLLATE BINARY) IS (CAST({cast} AS TEXT) COLLATE BINARY)"
        f" WHEN 'integer' THEN CASE WHEN typeof({cast}) = 'text'"
        f" THEN +{value} IS CAST({cast} AS INTEGER) ELSE +{value} IS +{cast} END"
        f" WHEN 'real' THEN CASE WHEN typeof({cast}) = 'text'"
        f" THEN +{value} IS CAST({cast} AS REAL) ELSE +{value} IS +{cast} END"
        f" ELSE 0 END))"
    )


def split_clauses(body):
    """Split the text inside ``CREATE TABLE (...)`` at its top-level commas.

    Commas inside parentheses and inside quoted text or identifiers stay in
    their clause.
    """
    clauses, start, depth, quote = [], 0, 0, None
    closing = {'"': '"', "'": "'", '`': '`', '[': ']'}
    for position, character in enumerate(body):
        if quote:
            if character == quote:
                quote = None
        elif character in closing:
            quote = closing[character]
        elif character == '(':
            depth += 1
        elif character == ')':
            depth -= 1
        elif character == ',' and depth == 0:
            clauses.append(body[start:position].strip(SPACES))
            start = position + 1
    clauses.append(body[start:].strip(SPACES))
    return clauses


def retype_clause(clause, name, old_type, new_type):
    """Return ``clause`` with the declared type of column ``name`` changed, or None."""
    spellings = (quote_identifier(name), name, f'[{name}]', '`' + name.replace('`', '``') + '`')
    for spelling in spellings:
        if clause[:len(spelling)].lower() != spelling.lower():
            continue
        rest = clause[len(spelling):]
        if not rest or rest[0] not in SPACES:
            continue
        rest = rest.lstrip(SPACES)
        if rest[:len(old_type)].lower() != old_type.lower():
            continue
        tail = rest[len(old_type):]
        if tail and tail[0] not in SPACES:
            continue
        return f'{spelling} {new_type}{tail}'
    return None


def sql_literal(text):
    return "'" + text.replace("'", "''") + "'"


def conversion_plan(db, schema, table, columns, desired_names, *, force=False, backup=False, checks=None):
    """Return the rebuild statements, the lost-value count per column and a blocking reason.

    ``columns`` holds one dictionary per converted column with ``name``, the
    new declared ``type`` and the target ``affinity``. Without force or backup,
    a lost value blocks the plan. With force, each lost value becomes NULL.
    With backup, each column with lost values also keeps its original values in
    ``<column>_bck``.
    """
    q_schema = quote_identifier(schema)
    dest = f'{q_schema}.{quote_identifier(table)}'
    catalog = f'{q_schema}.sqlite_schema'
    info = db.execute(
        'SELECT name, type, "notnull", pk, hidden FROM pragma_table_xinfo(?, ?) ORDER BY cid',
        (table, schema)).fetchall()
    objects = db.execute(
        f'SELECT name, type, sql FROM {catalog} WHERE tbl_name = ? AND sql IS NOT NULL ORDER BY rowid',
        (table,)).fetchall()
    table_list = db.execute(
        'SELECT type, wr FROM pragma_table_list WHERE schema = ? AND name = ?', (schema, table)).fetchone()
    temp_trigger = db.execute(
        "SELECT 1 FROM sqlite_temp_schema WHERE type = 'trigger' AND tbl_name = ? COLLATE NOCASE",
        (table,)).fetchone()
    has_sequence = db.execute(
        f"SELECT 1 FROM {catalog} WHERE name = 'sqlite_sequence'").fetchone() is not None

    by_name = {row[0]: row for row in info}
    table_sql = next((sql for _, kind, sql in objects if kind == 'table'), None)
    names_lower = {row[0].lower() for row in info}
    rowid = next((alias for alias in ROWID_ALIASES if alias not in names_lower), None)
    unsupported = (
        table_sql is None or '(' in table or rowid is None
        or '--' in table_sql or '/*' in table_sql.replace('/* asqueel:conversion-backup */', '')
        or table_list is None or table_list[0] != 'table' or table_list[1]
        or any(row[4] for row in info)
        or any(by_name.get(column['name']) is None or by_name[column['name']][3] for column in columns)
        or temp_trigger is not None
        or any(kind not in ('index', 'trigger') for _, kind, _ in objects if kind != 'table')
    )
    if unsupported:
        return [], {}, 'unsupported table definition for lossless conversion'

    affinity = {column['name']: column['affinity'] for column in columns}
    q = {row[0]: quote_identifier(row[0]) for row in info}

    # Count the lost values; without force or backup, one lost value blocks.
    losses = {}
    for column in columns:
        name = column['name']
        condition = exact_condition(q[name], affinity[name])
        if checks is not None:
            count, _ = checks.add(schema, table, name, f'NOT {condition}', by_name[name][1], column['type'])
            if count and not (force or backup):
                return [], {}, 'conversion would lose values'
            if count:
                losses[name] = count
        elif force or backup:
            count = db.execute(f'SELECT count(*) FROM {dest} WHERE NOT {condition}').fetchone()[0]
            if count:
                losses[name] = count
        elif db.execute(f'SELECT EXISTS(SELECT 1 FROM {dest} WHERE NOT {condition})').fetchone()[0]:
            return [], {}, 'conversion would lose values'

    used = names_lower | {name.lower() for name in desired_names}
    for name in losses:
        if by_name[name][2]:
            return [], {}, f'{name}: NOT NULL prevents replacing incompatible values'
        if backup and f'{name}_bck'.lower() in used:
            return [], {}, f'{name}: backup column name already in use'
    kept = [name for name in losses if backup]

    # Change the declared types in the stored CREATE TABLE text.
    opening = table_sql.index('(')
    closing = table_sql.rindex(')')
    clauses = split_clauses(table_sql[opening + 1:closing])
    edited = 0
    for position, clause in enumerate(clauses):
        for column in columns:
            name = column['name']
            replacement = retype_clause(clause, name, by_name[name][1], column['type'])
            if replacement is None:
                continue
            if name in kept:
                replacement += f', {quote_identifier(name + "_bck")} {by_name[name][1]} DEFAULT ({BACKUP_DEFAULT})'
            clauses[position] = replacement
            edited += 1
            break
    if edited != len(columns):
        return [], {}, 'unsupported table definition for lossless conversion'
    create_sql = f'CREATE TABLE {dest} ({", ".join(clauses)}){table_sql[closing + 1:]}'

    plain = [row[0] for row in info]
    snapshot = ','.join(f'{name}|{kind}|{sql}' for name, kind, sql in objects)
    rows = 'temp."__asq_rows"'
    sequence = 'temp."__asq_sequence"'
    statements = [
        f'CREATE TEMP TABLE {VERIFY_TABLE} (ok INTEGER CONSTRAINT lossless_conversion NOT NULL)',
        f'INSERT INTO temp.{VERIFY_TABLE} SELECT nullif((SELECT foreign_keys FROM pragma_foreign_keys) = 0'
        f" AND NOT EXISTS(SELECT 1 FROM sqlite_temp_schema WHERE type = 'trigger'"
        f' AND tbl_name = {sql_literal(table)} COLLATE NOCASE), 0)',
        f"INSERT INTO temp.{VERIFY_TABLE} SELECT nullif((SELECT group_concat(name || '|' || type || '|' || sql)"
        f' FROM (SELECT name, type, sql FROM {catalog} WHERE tbl_name = {sql_literal(table)}'
        f' AND sql IS NOT NULL ORDER BY rowid)) IS {sql_literal(snapshot)}, 0)',
        f'CREATE TEMP TABLE "__asq_rows" AS SELECT +{rowid} AS "__asq_rid", '
        + ', '.join(f'+{q[name]} AS {q[name]}' for name in plain) + f' FROM {dest}',
        'CREATE TEMP TABLE "__asq_sequence" (seq)',
    ]
    if has_sequence:
        statements.append(f'INSERT INTO {sequence} SELECT seq FROM {q_schema}.sqlite_sequence'
                          f' WHERE name = {sql_literal(table)}')
    statements += [f'DROP TABLE {dest}', create_sql]

    targets, values = [rowid], ['o."__asq_rid"']
    for name in plain:
        targets.append(q[name])
        if name in affinity:
            old = f'o.{q[name]}'
            values.append(f'CASE WHEN {exact_condition(old, affinity[name])} THEN CAST({old} AS {affinity[name]}) END')
            if name in kept:
                targets.append(quote_identifier(f'{name}_bck'))
                values.append(old)
        else:
            values.append(f'o.{q[name]}')
    statements.append(f'INSERT OR ABORT INTO {dest} ({", ".join(targets)}) SELECT {", ".join(values)} FROM {rows} AS o')

    joined = f'{rows} AS o JOIN {dest} AS n ON n.{rowid} = o."__asq_rid"'
    statements.append(f'INSERT INTO temp.{VERIFY_TABLE} SELECT nullif((SELECT count(*) FROM {rows})'
                      f' = (SELECT count(*) FROM {dest}), 0)')
    for name in affinity:
        statements.append(
            f'INSERT INTO temp.{VERIFY_TABLE} SELECT nullif((SELECT count(*) FROM {joined}'
            f' WHERE o.{q[name]} IS NOT NULL AND n.{q[name]} IS NULL) = {losses.get(name, 0)}, 0)')
        if name in kept:
            backup_column = quote_identifier(f'{name}_bck')
            statements.append(
                f'INSERT INTO temp.{VERIFY_TABLE} SELECT nullif(NOT EXISTS(SELECT 1 FROM {joined}'
                f' WHERE typeof(n.{backup_column}) IS NOT typeof(o.{q[name]})'
                f' OR (+n.{backup_column} COLLATE BINARY) IS NOT (+o.{q[name]} COLLATE BINARY)), 0)')

    if has_sequence:
        statements += [
            f'DELETE FROM {q_schema}.sqlite_sequence WHERE name = {sql_literal(table)}'
            f' AND EXISTS(SELECT 1 FROM {sequence})',
            f'INSERT INTO {q_schema}.sqlite_sequence (name, seq) SELECT {sql_literal(table)}, seq FROM {sequence}',
        ]
    for _, kind, sql in objects:
        if kind == 'table':
            continue
        # Qualify the new object with the schema: "CREATE [UNIQUE] INDEX name" / "CREATE TRIGGER name".
        prefix = len('CREATE UNIQUE INDEX ') if sql.upper().startswith('CREATE UNIQUE INDEX ') else (
            len('CREATE INDEX ') if kind == 'index' else len('CREATE TRIGGER '))
        statements.append(f'{sql[:prefix]}{q_schema}.{sql[prefix:]}')
    statements += [f'DROP TABLE {sequence}', f'DROP TABLE {rows}', f'DROP TABLE temp.{VERIFY_TABLE}']
    return statements, losses, None
