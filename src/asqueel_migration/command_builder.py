"""
command_builder.py - SQL migration command generation
=======================================================

This module contains the :class:`CommandBuilderMixin`, responsible for
translating change events (added, changed, removed) into concrete
SQL commands.

Handler architecture
---------------------

The mixin provides handler methods with the naming convention ``{event}_{entity}``:

- ``added_db``, ``added_schema``, ``added_table``, ``added_column``, ...
- ``changed_table``, ``changed_column``, ``changed_index``, ...
- ``removed_table``, ``removed_column``, ``removed_index``, ...

These handlers are called by ``prepareMigrationCommands()`` (in the migrator)
via dynamic dispatch::

    handler = getattr(self, f'{evt}_{entity}', self.missing_handler_cb)
    handler(**kw)

Each handler generates a SQL fragment and stores it in the
``self.commands`` structure, a nested defaultdict with this hierarchy::

    commands['db']
    +-- 'command': CREATE DATABASE SQL (if DB doesn't exist)
    +-- 'extensions': {ext_name: {'command': CREATE EXTENSION SQL}}
    +-- 'schemas': {schema_name: {
            'command': CREATE SCHEMA SQL,
            'tables': {table_name: {
                'command': CREATE TABLE SQL (for new tables),
                'pre_commands': [...],  (column backups for conversions)
                'columns': {col_name: {'command': ADD/ALTER COLUMN SQL}},
                'indexes': {idx_name: {'command': CREATE INDEX SQL}},
                'relations': {rel_name: {'command': ADD FK SQL}},
                'constraints': {cst_name: {'command': ADD/DROP CONSTRAINT SQL}}
            }}
        }}

Type conversions
-----------------

The most complex handling is in ``changed_column`` for dtype changes.
Conversions follow this logic:

1. **Any type -> text**: always possible (PostgreSQL does implicit cast).
   Exception: bytea -> text uses ``encode(col, 'hex')``.

2. **Supported conversion** (present in ``adapter.TYPE_CONVERSIONS``):
   - ``None`` or ``True``: simple conversion with ALTER TYPE
   - ``str``: complex conversion with USING clause
   Planning counts the lost values. A value is lost when the inverse
   conversion does not give back the original value.
     - No lost value: the conversion runs in all modes
     - Lost values, default mode: the change is skipped and blocks apply
     - Lost values, ``--force``: each lost value becomes NULL
     - Lost values, ``--backup``: as ``--force``; ``<column>_bck`` keeps
       the original values with the original type

3. **Unsupported conversion**:
   - If column is empty: DROP + ADD (rebuild)
   - If column has data: raises exception

Removal operations
-------------------

Most removals are disabled (no-op with ``pass``) for safety. Only
``removed_column`` actually generates a DROP COLUMN.
Removals are further controlled by the ``removeDisabled`` flag
in the migrator.

Name handling
--------------

Constraint, FK and index names are compared via hash.
The ``ignore_constraint_name`` flag (default True) prevents generating
RENAME when the only difference is the constraint name (which
may differ between ORM and DB but be semantically equivalent).
"""

import re

from .exceptions import SqlMigrationError
from .sqlite_conversion import AFFINITIES, BACKUP_DEFAULT
from .structures import hashed_name

# Marks a PostgreSQL backup column; automatic column removal keeps it.
BACKUP_COMMENT = 'asqueel:conversion-backup'


class CommandBuilderMixin:
    """Mixin providing handlers for generating SQL migration commands.

    This mixin is composed into the :class:`SqlMigrator` class and
    requires the host to have these attributes:
    - ``db``: database object with ``db.adapter``
    - ``commands``: nested defaultdict for storing commands
    - ``force``: flag for forcing type conversions
    - ``backup``: flag for creating backups before conversions
    - ``ignore_constraint_name``: flag for ignoring name differences
    - ``removeDisabled``: flag for disabling removals
    """

    warnings: list[str]
    skipped: list[dict[str, str]]

    def missing_handler_cb(self, **kwargs):
        """Fallback handler for events without a specific handler.

        Used when dynamic dispatch in ``prepareMigrationCommands``
        doesn't find a handler for the event+entity combination.

        Returns:
            str: Message with kwargs for debugging.
        """
        return f'missing {kwargs}'

    def record_skipped(self, capability: str, context: str, *, action: str = "skipped") -> None:
        """Keep machine-readable omissions alongside the legacy warning text."""
        warning = f"unsupported '{capability}': {action} {context}"
        self.skipped.append({"capability": capability, "context": context, "warning": warning})
        self.warnings.append(warning)

    def unsupported(self, capability, context):
        """Record a warning and return True if the dialect lacks ``capability``.

        Used to gate DDL operations (see ``BaseWriter.CAPABILITIES``): the
        handler skips the command and the skip surfaces in
        ``migrator.warnings`` instead of failing the migration.
        """
        if capability in self.db.adapter.capabilities:
            return False
        self.record_skipped(capability, context)
        return True

    # -------------------------------------------------------------------
    # Helpers for navigating the command structure
    # -------------------------------------------------------------------

    def schema_tables(self, schema_name):
        """Access the tables dictionary of a schema in the commands.

        Shortcut for navigating ``self.commands['db']['schemas'][schema]['tables']``.

        Args:
            schema_name: Name of the schema.

        Returns:
            defaultdict: Dictionary of tables with their commands.
        """
        return self.commands['db']['schemas'][schema_name]['tables']

    # -------------------------------------------------------------------
    # ADDED handlers: creation of new entities
    # -------------------------------------------------------------------

    def added_db(self, item=None, **kwargs):
        """Generate the CREATE DATABASE command and delegate schema creation.

        When the database doesn't exist, all ORM content is emitted as
        "added". This handler creates the DB and iterates over schemas.

        Args:
            item: DB entity dictionary with ``entity_name`` and ``schemas``.
        """
        # Connection settings own the physical destination. The producer's
        # root name can be a logical model label, including on first creation.
        self.commands['db']['command'] = self.db.adapter.createDbSql(
            self.db.get_dbname(), 'UNICODE'
        )
        # A fresh database needs its extensions before any dependent column.
        for extension in item.get('extensions', {}).values():
            self.added_extension(item=extension)
        for schema in item['schemas'].values():
            self.added_schema(item=schema)

    def added_schema(self, item=None, **kwargs):
        """Generate the CREATE SCHEMA command and delegate table creation.

        Args:
            item: Schema entity dictionary with ``entity_name`` and ``tables``.
        """
        schema_name = item['entity_name']
        self.commands['db']['schemas'][schema_name]['command'] = (
            self.db.adapter.createSchemaSql(schema_name)
        )
        for function in item.get('functions', {}).values():
            self.added_function(function)
        for table in item['tables'].values():
            self.added_table(item=table)

    def added_table(self, item=None, **kwargs):
        """Generate the complete CREATE TABLE command with columns, PK and constraints.

        The command includes:
        1. Column definitions (via ``columnSql``)
        2. PRIMARY KEY clause
        3. Inline constraints (e.g. multi-column UNIQUE)
        4. After CREATE TABLE: indexes and FK relations

        If the table has no columns, creation is skipped.

        Args:
            item: Table entity dictionary with ``columns``, ``attributes``,
                ``constraints``, ``indexes``, ``relations``.
        """
        sqltablename = self.tableSqlName(item)
        substatements = []
        if not item['columns']:
            # Table cannot be created without columns
            return
        for col in item['columns'].values():
            substatements.append(self.columnSql(col).strip())
        if item["attributes"]["pkeys"]:
            substatements.append('PRIMARY KEY (' + ','.join(
                self.db.adapter.adaptSqlName(col)
                for col in item['attributes']['pkeys'].split(',')
            ) + ')')

        # Inline constraints in CREATE TABLE (e.g. multi-column UNIQUE)
        for const_item in item['constraints'].values():
            constattr = const_item['attributes']
            const_sql = self.db.adapter.struct_constraint_sql(
                const_item['entity_name'], constattr['constraint_type'],
                columns=constattr.get('columns'),
                check_clause=constattr.get('check_clause')
            )
            substatements.append(const_sql)

        inline_fks = 'inline_foreign_keys' in self.db.adapter.capabilities
        if inline_fks:
            substatements.extend(self.foreignKeySql(rel) for rel in item['relations'].values())

        joined_substatements = ',\n '.join(substatements)
        sql = f"CREATE TABLE {sqltablename}(\n {joined_substatements}\n);"
        for trigger in item.get('triggers', {}).values():
            self.added_trigger(trigger)
        self.schema_tables(item['schema_name'])[item['table_name']]['command'] = sql

        # Comments are standalone statements emitted after the table commands
        if item['attributes'].get('comment'):
            self.add_post_command(
                item['schema_name'], item['table_name'],
                self.db.adapter.struct_comment_on_table_sql(
                    item['schema_name'], item['table_name'],
                    item['attributes']['comment']
                )
            )
        for col in item['columns'].values():
            if col['attributes'].get('comment'):
                self.add_post_command(
                    item['schema_name'], item['table_name'],
                    self.db.adapter.struct_comment_on_column_sql(
                        item['schema_name'], item['table_name'],
                        col['entity_name'], col['attributes']['comment']
                    )
                )

        # Indexes and relations are created after CREATE TABLE
        for index_item in item['indexes'].values():
            self.added_index(item=index_item)
        if not inline_fks:
            for rel_item in item['relations'].values():
                self.added_relation(item=rel_item)

    def add_post_command(self, schema_name, table_name, sql):
        """Queue a standalone statement to run after the table's commands.

        Used for statements that cannot be ALTER TABLE clauses (e.g.
        ``COMMENT ON``). The executor emits them last for the table.

        Args:
            schema_name: Name of the schema.
            table_name: Name of the table.
            sql: Statement without trailing semicolon.
        """
        table_dict = self.schema_tables(schema_name)[table_name]
        if 'post_commands' not in table_dict:
            table_dict['post_commands'] = []
        table_dict['post_commands'].append(sql)

    def added_column(self, item=None, **kwargs):
        """Generate the ADD COLUMN command for a new column.

        The command is a SQL fragment to be used with ALTER TABLE.
        A column comment becomes a standalone post command.

        Args:
            item: Column entity dictionary.
        """
        sql = self.db.adapter.struct_add_column_sql(self.columnSql(item))
        table_dict = self.schema_tables(item['schema_name'])[item['table_name']]
        columns_dict = table_dict['columns']
        columns_dict[item['entity_name']]['command'] = sql
        if item['attributes'].get('comment'):
            self.add_post_command(
                item['schema_name'], item['table_name'],
                self.db.adapter.struct_comment_on_column_sql(
                    item['schema_name'], item['table_name'],
                    item['entity_name'], item['attributes']['comment']
                )
            )

    def added_index(self, item=None, **kwargs):
        """Generate the CREATE INDEX command.

        Args:
            item: Index entity dictionary with attributes
                (columns, method, with_options, etc.).
        """
        table_dict = self.schema_tables(item['schema_name'])[item['table_name']]
        indexes_dict = table_dict['indexes']
        indexes_dict[item['entity_name']]['command'] = self.createIndexSql(item)

    def added_relation(self, item=None, **kwargs):
        """Generate the ADD CONSTRAINT ... FOREIGN KEY command.

        The SQL fragment includes ON DELETE, ON UPDATE,
        DEFERRABLE and INITIALLY DEFERRED clauses if specified.

        Args:
            item: Relation entity dictionary with FK attributes.
        """
        if 'inline_foreign_keys' in self.db.adapter.capabilities and self.unsupported(
            'add_constraint', f"foreign key on {item['schema_name']}.{item['table_name']}"
        ):
            return
        table_dict = self.schema_tables(item['schema_name'])[item['table_name']]
        table_dict['relations'][item['entity_name']] = {
            "command": f'ADD {self.foreignKeySql(item)}'
        }

    def foreignKeySql(self, item):
        """Generate a foreign key clause usable inline or after ADD."""
        relattr = item['attributes']
        return self.db.adapter.struct_foreign_key_sql(
            fk_name=item['entity_name'],
            columns=relattr['columns'],
            related_table=relattr['related_table'],
            related_schema=relattr['related_schema'],
            related_columns=relattr['related_columns'],
            on_delete=relattr.get('on_delete'),
            on_update=relattr.get('on_update'),
            deferrable=relattr.get('deferrable'),
            initially_deferred=relattr.get('initially_deferred')
        )

    def added_constraint(self, item=None, **kwargs):
        """Generate the ADD CONSTRAINT command (multi-column UNIQUE or CHECK).

        Args:
            item: Constraint entity dictionary with type and columns
                or check_clause.
        """
        if self.unsupported(
            'add_constraint',
            f"constraint {item['attributes']['constraint_name']} on "
            f"{item['schema_name']}.{item['table_name']}"
        ):
            return
        table_dict = self.schema_tables(item['schema_name'])[item['table_name']]
        constraints_dict = table_dict['constraints']
        sql = self.db.adapter.struct_constraint_sql(
            schema_name=item['schema_name'],
            table_name=item['table_name'],
            constraint_name=item['attributes']['constraint_name'],
            constraint_type=item['attributes']['constraint_type'],
            columns=item['attributes'].get('columns'),
            check_clause=item['attributes'].get('check_clause')
        )
        constraints_dict[item['entity_name']] = {
            "command": f'ADD {sql}'
        }

    def prepare_programs(self):
        """Opt-in containers: legacy models never claim unrelated routines or triggers."""
        self.program_hooks = {}
        prefix = self.ormStructure['root'].pop('program_prefix', None)
        live = (self.sqlStructure or {}).get('root', {}).get('schemas', {})
        for schema, owner in self.ormStructure['root']['schemas'].items():
            current = live.get(schema, {})
            for obj, old, kind in [(owner, current, 'functions'), *(
                (table, current.get('tables', {}).get(name, {}), 'triggers')
                for name, table in owner['tables'].items()
            )]:
                if prefix and old.get(kind):
                    old[kind] = {k: v for k, v in old[kind].items() if k.startswith(prefix)}
                    if old[kind]:
                        obj.setdefault(kind, {})
                        remaining = old[kind].keys() - obj[kind].keys()
                        if remaining and self.removeDisabled:
                            self.warnings.append(
                                f"{schema}: {kind} still active without allow_removals: {sorted(remaining)}")
                if kind not in obj:
                    # No declaration means this collection is outside the managed model.
                    old.pop(kind, None)
                    continue
                if kind not in self.db.adapter.capabilities:
                    if obj[kind]:
                        self.record_skipped(kind, schema)
                    obj.pop(kind)
                    continue
                if old:
                    old.setdefault(kind, {})
                if kind == 'triggers' and schema not in self.readOnly_schemas:
                    for name, item in obj[kind].items():
                        sql = item.pop('on_change_sql', None)
                        if sql:
                            self.program_hooks[schema, item['table_name'], name] = (item, sql)

    def added_function(self, item, **kwargs):
        key = (item['schema_name'], item['entity_name'])
        self.commands['db']['functions'][key] = self.db.adapter.writer.create_function_sql(item)

    def changed_function(self, item, **kwargs):
        key = (item['schema_name'], item['entity_name'])
        old = self.sqlStructure['root']['schemas'][key[0]]['functions'][key[1]]
        if old['attributes']['return_type'] != item['attributes']['return_type']:
            if self.removeDisabled:
                self.record_skipped('function_return_type', f'{key}: explicit removal required')
                return
            self.removed_function(old)
            self.added_function(item)
        elif all(value == old['attributes'].get(field) for field, value in item['attributes'].items()
                 if field not in ('volatility', 'security')):
            self.commands['db']['functions'][key] = self.db.adapter.writer.alter_function_sql(item)
        else:
            self.commands['db']['functions'][key] = self.db.adapter.writer.create_function_sql(item, replace=True)

    def removed_function(self, item, **kwargs):
        key = (item['schema_name'], item['entity_name'])
        self.commands['db']['drop_functions'][key] = self.db.adapter.writer.drop_function_sql(item)

    def added_trigger(self, item, **kwargs):
        key = (item['schema_name'], item['table_name'], item['entity_name'])
        self.commands['db']['triggers'][key] = self.db.adapter.writer.create_trigger_sql(item)

    def changed_trigger(self, item, **kwargs):
        self.removed_trigger(item)
        self.added_trigger(item)

    def removed_trigger(self, item, **kwargs):
        key = (item['schema_name'], item['table_name'], item['entity_name'])
        self.commands['db']['drop_triggers'][key] = self.db.adapter.writer.drop_trigger_sql(item)

    def plan_program_hooks(self):
        """Backfill after all triggers are ready, once per changed trigger or function."""
        commands = self.commands.get('db', {})
        for key, (item, sql) in self.program_hooks.items():
            a = item['attributes']
            function = (a['function_schema'], a['function_name'] + '()')
            if key in commands.get('triggers', {}) or function in commands.get('functions', {}):
                commands.setdefault('program_hooks', []).append(sql.rstrip().rstrip(';') + ';')

    def added_extension(self, item=None, **kwargs):
        """Generate the CREATE EXTENSION command.

        Args:
            item: Extension entity dictionary.
        """
        self.commands['db']['extensions'][item['entity_name']]['command'] = (
            self.db.adapter.struct_create_extension_sql(
                extension_name=item['entity_name']
            )
        )

    def added_event_trigger(self, item=None, **kwargs):
        """Handler for added event triggers. Currently no-op."""
        pass

    # -------------------------------------------------------------------
    # CHANGED handlers: modification of existing entities
    # -------------------------------------------------------------------

    def changed_table(self, item=None, changed_attribute=None,
                      oldvalue=None, newvalue=None, **kwargs):
        """Handle changes in table attributes.

        Currently only handles primary key changes:
        generates DROP of the old PK + ADD of the new PK.

        Args:
            item: Table dictionary.
            changed_attribute: Name of the changed attribute.
            oldvalue: Previous value.
            newvalue: New value.
        """
        schema_name = item['schema_name']
        table_name = item['table_name']
        if changed_attribute == 'pkeys':
            drop_pk_sql = self.db.adapter.struct_drop_table_pkey_sql(
                schema_name, table_name
            )
            add_pk_sql = self.db.adapter.struct_add_table_pkey_sql(
                schema_name, table_name, newvalue
            )
            self.schema_tables(schema_name)[table_name]['command'] = (
                f"{drop_pk_sql}\n{add_pk_sql}"
            )
        elif changed_attribute == 'comment':
            # COMMENT ON is an idempotent replace; None clears the comment
            self.add_post_command(
                schema_name, table_name,
                self.db.adapter.struct_comment_on_table_sql(
                    schema_name, table_name, newvalue
                )
            )

    def is_empty_column(self, item):
        """Check if a database column is empty (all NULL).

        Used before type conversions to determine if it is safe
        to proceed without risk of data loss.

        Args:
            item: Column dictionary with schema_name, table_name,
                column_name.

        Returns:
            bool: True if the column contains no non-NULL values.
        """
        if self._conversion_checks is not None:
            schema, table, name = item['schema_name'], item['table_name'], item['column_name']
            actual = self.sqlStructure['root']['schemas'][schema]['tables'][table]['columns'][name]
            nonnull, _ = self._conversion_checks.add(
                schema, table, name, f'{self.db.adapter.adaptSqlName(name)} IS NOT NULL',
                actual['attributes']['dtype'], item['attributes']['dtype'])
            return not nonnull
        empty = self.db.adapter.struct_is_empty_column(
            schema_name=item['schema_name'],
            table_name=item['table_name'],
            column_name=item['column_name']
        )
        if empty:
            col = self.db.adapter.adaptSqlName(item['column_name'])
            self._guard_conversion(item, f'{col} IS NOT NULL', 0)
        return empty

    def _guard_conversion(self, item, predicate, expected):
        if getattr(self.db.adapter, 'execute_guarded_ddl', None):
            key = (item['schema_name'], item['table_name'])
            self._conversion_guards.setdefault(key, []).append((predicate, expected))

    def changed_column(self, item=None, changed_attribute=None,
                       oldvalue=None, newvalue=None, **kwargs):
        """Handle changes in column attributes.

        This is the most complex handler. It handles four types of changes:

        **size**: Change in column size.
        If there is no existing command with USING (from dtype conversion),
        generates a simple ALTER TYPE. If there is a USING, only updates
        the type in the existing command.

        **dtype**: Change in data type. Logic follows a priority cascade:

        1. Any type -> text: always possible
           (bytea -> text uses encode(col, 'hex'))
        2. Conversion in TYPE_CONVERSIONS:
           - None/True: simple ALTER TYPE
           - str (USING expression)
           - lost values: skipped by default; NULL with --force;
             NULL plus <column>_bck with --backup
        3. Unsupported conversion:
           - empty column: DROP + ADD (complete rebuild)
           - non-empty column: exception

        **notnull**: Addition or removal of NOT NULL constraint.

        **unique**: Addition or removal of UNIQUE constraint.

        **generated_expression**: Never altered; recorded as skipped
        ``alter_generated_expression`` (see ``changed_generated_expression``).

        **extra_sql**: Ignored (not auto-migratable).

        Args:
            item: Column dictionary with all updated attributes.
            changed_attribute: Name of the changed attribute.
            oldvalue: Previous value in the DB.
            newvalue: New value from the ORM.
        """
        if (changed_attribute in ('size', 'dtype')
                and 'lossless_column_conversion' in self.db.adapter.capabilities):
            schema, table, column = item['schema_name'], item['table_name'], item['entity_name']
            actual = self.sqlStructure['root']['schemas'][schema]['tables'][table]
            before = actual['columns'][column]['attributes']['dtype']
            after = item['attributes']['dtype']
            pkeys = (actual['attributes'].get('pkeys') or '').split(',')
            if before in AFFINITIES and after in AFFINITIES and column not in pkeys:
                changes = self.schema_tables(schema)[table].setdefault('sqlite_conversions', {})
                changes[column] = {
                    'name': column,
                    'type': self.db.adapter.columnSqlType(after, item['attributes'].get('size')),
                    'affinity': AFFINITIES[after],
                }
                return
        if changed_attribute in ('size', 'dtype') and self.unsupported(
            'alter_column_type',
            f"{changed_attribute} change on {item['schema_name']}."
            f"{item['table_name']}.{item['entity_name']}"
        ):
            return
        table_dict = self.schema_tables(item['schema_name'])[item['table_name']]
        columns_dict = table_dict['columns']
        column_name = item['entity_name']

        if changed_attribute == 'size' and not item.get('_rebuilt'):
            # A dtype change writes the new size too and can block the conversion.
            before = self.sqlStructure['root']['schemas'][item['schema_name']]['tables'][
                item['table_name']]['columns'][column_name]['attributes']['dtype']
            after = item['attributes']['dtype']
            if before == after or (before, after) in getattr(self.db.adapter, 'TYPE_COMPATIBILITY', ()):
                if before == after == 'VEC':
                    self._change_vector_dimension(item, columns_dict, column_name)
                elif 'conversion_loss_rule' in self.db.adapter.capabilities:
                    # A shorter length or a smaller scale can lose values too.
                    self._apply_type_conversion(item, table_dict, columns_dict, column_name, before, after)
                elif self._size_widens(oldvalue, newvalue) or self.is_empty_column(item):
                    self._handle_size_change(item, columns_dict, column_name)
                else:
                    self.record_skipped(
                        'alter_column_type',
                        f"{item['schema_name']}.{item['table_name']}.{column_name}: "
                        f'size {oldvalue} -> {newvalue} on a populated column needs an explicit migration')

        elif changed_attribute == 'dtype':
            self._handle_dtype_change(
                item, table_dict, columns_dict, column_name,
                oldvalue, newvalue
            )

        elif changed_attribute == 'notnull':
            if newvalue:
                columns_dict[column_name]['command'] = (
                    self.db.adapter.struct_add_not_null_sql(
                        column_name=column_name,
                        schema_name=item['schema_name'],
                        table_name=item['table_name']
                    )
                )
            else:
                columns_dict[column_name]['command'] = (
                    self.db.adapter.struct_drop_not_null_sql(
                        column_name=column_name,
                        schema_name=item['schema_name'],
                        table_name=item['table_name'],
                    )
                )

        elif changed_attribute == 'unique':
            if newvalue:
                if self.unsupported(
                    'add_constraint',
                    f"unique on {item['schema_name']}."
                    f"{item['table_name']}.{column_name}"
                ):
                    return
                self.addColumnUniqueConstraint(item)
            else:
                if self.unsupported(
                    'drop_constraint',
                    f"unique removal on {item['schema_name']}."
                    f"{item['table_name']}.{column_name}"
                ):
                    return
                self.dropColumnUniqueness(item, table_dict)

        elif changed_attribute == 'comment':
            # COMMENT ON is an idempotent replace; None clears the comment
            self.add_post_command(
                item['schema_name'], item['table_name'],
                self.db.adapter.struct_comment_on_column_sql(
                    item['schema_name'], item['table_name'],
                    column_name, newvalue
                )
            )

        elif changed_attribute == 'generated_expression':
            self.changed_generated_expression(item, oldvalue, newvalue)

        elif changed_attribute == 'extra_sql':
            # Not automatically migratable
            return

    def changed_generated_expression(self, item, oldvalue, newvalue):
        """Record a generated expression change as skipped.

        No dialect alters a generated expression in place: the change needs
        an explicit migration. Texts that the reader judges equal (spacing,
        comments, PostgreSQL deparsing) are no change. A reader that does
        not read generated expressions reports none, so its columns always
        differ and nothing is recorded.
        """
        reader = self._conversion_reader or self.db.adapter.reader
        if not reader.reads_generated_expressions:
            return
        schema_name, table_name = item['schema_name'], item['table_name']
        if oldvalue and newvalue and reader.same_generated_expression(
                schema_name, table_name, newvalue, oldvalue):
            return
        self.record_skipped(
            'alter_generated_expression',
            f"{schema_name}.{table_name}.{item['entity_name']}; explicit migration required"
        )

    def dropColumnUniqueness(self, item, table_dict):
        """Legacy #1425: drop every actual object enforcing column uniqueness."""
        schema, table = item['schema_name'], item['table_name']
        key = (schema, table, item['entity_name'])
        for kind, name in self.column_unique_objects.get(key, ()):
            if kind == 'constraint':
                sql = self.db.adapter.struct_drop_constraint_sql(
                    constraint_name=name, schema_name=schema, table_name=table)
                table_dict['constraints'][f'drop_{name}'] = {'command': sql}
            else:
                sql = self.db.adapter.struct_drop_index_sql(schema, table, name)
                table_dict['indexes'][f'drop_{name}'] = {'command': sql}

    @staticmethod
    def _size_widens(oldsize, newsize):
        """Return True if every value of the old size fits the new size.

        Sizes are ``n`` or ``min:max`` (length) and ``precision,scale``
        (numeric). No size means no limit.
        """
        def limits(size):
            if size in (None, ''):
                return None
            text = str(size)
            if ',' in text:
                precision, scale = (int(part) for part in text.split(','))
                return (precision - scale, scale)
            return (int(text.split(':')[-1]),)

        before, after = limits(oldsize), limits(newsize)
        if after is None:
            return True
        if before is None or len(before) != len(after):
            return False
        return all(new >= old for old, new in zip(before, after, strict=True))

    def _change_vector_dimension(self, item, columns_dict, column_name):
        """A dimension is an exact requirement. Never truncate, pad or erase embeddings."""
        size = item['attributes'].get('size')
        if size:
            quote = self.db.adapter.adaptSqlName
            schema, table = item['schema_name'], item['table_name']
            col = quote(column_name)
            # Unlike a scalar cast, a vector cast with the wrong dimension raises.
            predicate = f'{col} IS NOT NULL AND vector_dims({col}) <> {int(size)}'
            if self._conversion_checks is not None:
                mismatch, _ = self._conversion_checks.add(schema, table, column_name, predicate, 'VEC', 'VEC')
            else:
                mismatch = self.db.execute(
                    f'SELECT EXISTS (SELECT 1 FROM {quote(schema)}.{quote(table)} WHERE {predicate})'
                ).fetchone()[0]
                self.db.commit()
                if not mismatch:
                    self._guard_conversion(item, predicate, 0)
            if mismatch:
                self.record_skipped('alter_column_type',
                                    f'{schema}.{table}.{column_name}: incompatible vector dimension {size}; '
                                    'regenerate embeddings before resizing')
                return
        self._handle_size_change(item, columns_dict, column_name)

    def _handle_size_change(self, item, columns_dict, column_name):
        """Handle column size change.

        If an existing command with USING clause already exists (from a previous
        dtype conversion), only updates the SQL type in the existing command.
        Otherwise generates a new ALTER TYPE.

        Args:
            item: Column dictionary.
            columns_dict: Table columns command dictionary.
            column_name: Name of the column.
        """
        existing_command = columns_dict[column_name].get('command', '')
        if 'USING' not in existing_command:
            new_sql_type = self.db.adapter.columnSqlType(
                dtype=item['attributes']['dtype'],
                size=item['attributes'].get('size')
            )
            columns_dict[column_name]['command'] = (
                self.db.adapter.struct_alter_column_sql(
                    column_name=column_name,
                    new_sql_type=new_sql_type,
                    schema_name=item['schema_name'],
                    table_name=item['table_name']
                )
            )
        else:
            # Update the SQL type in the existing USING command
            new_sql_type = self.db.adapter.columnSqlType(
                dtype=item['attributes']['dtype'],
                size=item['attributes'].get('size')
            )
            existing_command = columns_dict[column_name]['command']
            columns_dict[column_name]['command'] = re.sub(
                r'TYPE\s+\S+(\s+USING)',
                f'TYPE {new_sql_type}\\1',
                existing_command
            )

    def _handle_dtype_change(self, item, table_dict, columns_dict,
                             column_name, oldvalue, newvalue):
        """Handle column dtype change.

        Implements the priority cascade for type conversions:
        text -> always ok, TYPE_CONVERSIONS -> various strategies,
        unsupported -> DROP+ADD or exception.

        Args:
            item: Column dictionary.
            table_dict: Table command dictionary.
            columns_dict: Columns command dictionary.
            column_name: Name of the column.
            oldvalue: Previous dtype in the DB.
            newvalue: New dtype from the ORM.
        """
        if (oldvalue, newvalue) in getattr(self.db.adapter, 'TYPE_COMPATIBILITY', ()):
            return
        if 'serial4' in (oldvalue, newvalue):
            raise SqlMigrationError(
                'Changing to or from serial4 requires an explicit migration; '
                'automatic conversion is not supported'
            )
        TEXT_TYPES = ('T', 'A', 'C', 'X', 'Z', 'P')

        # Generic rule: any type -> text is always possible. The base procedure
        # of the loss rule checks it too: a short text column can lose values.
        base_procedure = ('conversion_loss_rule' in self.db.adapter.capabilities
                          and not self.db.adapter.writer.ALTER_USING
                          and (oldvalue, newvalue) in self.db.adapter.TYPE_CONVERSIONS)
        if newvalue in TEXT_TYPES and oldvalue not in TEXT_TYPES and not base_procedure:
            new_sql_type = self.db.adapter.columnSqlType(
                dtype=item['attributes']['dtype'],
                size=item['attributes'].get('size')
            )
            if oldvalue == 'O':
                # Bytea requires special encoding
                conversion_expression = f'encode({self.db.adapter.adaptSqlName(column_name)}, \'hex\')'
                columns_dict[column_name]['command'] = (
                    self.db.adapter.struct_alter_column_with_conversion_sql(
                        column_name=column_name,
                        new_sql_type=new_sql_type,
                        conversion_expression=conversion_expression,
                        schema_name=item['schema_name'],
                        table_name=item['table_name']
                    )
                )
            else:
                # Simple conversion (PostgreSQL does implicit cast)
                columns_dict[column_name]['command'] = (
                    self.db.adapter.struct_alter_column_sql(
                        column_name=column_name,
                        new_sql_type=new_sql_type,
                        schema_name=item['schema_name'],
                        table_name=item['table_name']
                    )
                )
            return

        conversion_key = (oldvalue, newvalue)
        if conversion_key in self.db.adapter.TYPE_CONVERSIONS:
            self._apply_type_conversion(
                item, table_dict, columns_dict, column_name,
                oldvalue, newvalue
            )
        else:
            # Unsupported conversion
            if self.is_empty_column(item):
                # Empty column: DROP + ADD (complete rebuild)
                entity_name = item['entity_name']
                table_dict['columns'][f'rem_{entity_name}']['command'] = (
                    f'DROP COLUMN {self.db.adapter.adaptSqlName(entity_name)}'
                )
                self.added_column(item)
                item['_rebuilt'] = True
            else:
                self.record_skipped(
                    'alter_column_type',
                    f"{item['schema_name']}.{item['table_name']}.{item['entity_name']}: "
                    f'{oldvalue} -> {newvalue} on a populated column needs an explicit migration')

    def _apply_type_conversion(self, item, table_dict, columns_dict,
                               column_name, oldvalue, newvalue):
        """Apply a type conversion supported by TYPE_CONVERSIONS, or a size-only change.

        Planning counts the lost values. A value is lost when the inverse
        conversion does not give back the original value. Without lost
        values the conversion runs in all modes. With lost values:

        - default mode: the change is skipped as
          ``lossless_column_conversion`` and apply refuses the plan;
        - ``--force``: each lost value becomes NULL;
        - ``--backup``: as ``--force``, and ``<column>_bck`` keeps the
          original values with the original type.

        A NOT NULL column or a used backup name blocks a lossy conversion.
        Before commit, a check compares the lost values with the planned count.

        Args:
            item: Column dictionary.
            table_dict: Table command dictionary.
            columns_dict: Columns command dictionary.
            column_name: Name of the column.
            oldvalue: Previous dtype.
            newvalue: New dtype.
        """
        adapter = self.db.adapter
        actual_size = self.sqlStructure['root']['schemas'][item['schema_name']]['tables'][
            item['table_name']]['columns'][column_name]['attributes'].get('size')
        # A longer text column needs no dependency check: SQL Server widens an indexed nvarchar.
        text_widening = (oldvalue == newvalue and newvalue in ('A', 'C', 'T')
                         and self._size_widens(actual_size, item['attributes'].get('size')))
        refusal = None if text_widening else adapter.conversion_refusal(
            item['schema_name'], item['table_name'], column_name)
        if refusal:
            self.record_skipped(
                'alter_column_type', f"{item['schema_name']}.{item['table_name']}.{column_name}: {refusal}")
            return
        # A size-only change has no entry: it is a plain cast to the new type.
        conversion_def = adapter.TYPE_CONVERSIONS.get((oldvalue, newvalue))
        schema_name = item['schema_name']
        table_name = item['table_name']
        full_table = f'{adapter.adaptSqlName(schema_name)}.{adapter.adaptSqlName(table_name)}'
        column = adapter.adaptSqlName(column_name)
        new_sql_type = adapter.columnSqlType(
            dtype=item['attributes']['dtype'],
            size=item['attributes'].get('size')
        )
        actual_table = self.sqlStructure['root']['schemas'][schema_name]['tables'][table_name]
        actual = actual_table['columns'][column_name]['attributes']
        old_sql_type = adapter.columnSqlType(dtype=actual['dtype'], size=actual.get('size'))
        writer = adapter.writer
        new_dtype, new_size = item['attributes']['dtype'], item['attributes'].get('size')
        if not writer.ALTER_USING:
            converted = writer.conversion_cast_sql(column, new_dtype, new_size)
            exact = writer.exact_conversion_sql(
                column, converted, actual['dtype'], actual.get('size'), new_dtype, new_size)
        elif isinstance(conversion_def, str):
            converted = conversion_def.format(column_name=column, new_sql_type=new_sql_type)
            exact = f'({converted})::{old_sql_type} IS NOT DISTINCT FROM {column}'
        else:
            converted = f'{column}::{new_sql_type}'
            exact = f'({converted})::{old_sql_type} IS NOT DISTINCT FROM {column}'

        if self._conversion_checks is not None:
            lost, nulls = self._conversion_checks.add(
                schema_name, table_name, column_name, f'NOT ({exact})', oldvalue, newvalue)
        else:
            lost, nulls = self.db.execute(
                f'SELECT count(CASE WHEN NOT ({exact}) THEN 1 END), '
                f'count(CASE WHEN {column} IS NULL THEN 1 END) FROM {full_table}'
            ).fetchone()
            self.db.commit()
            self._guard_conversion(item, f'NOT ({exact})', lost)

        change_type = writer.ALTER_USING or writer.change_column_type_sql(
            column_name, new_dtype, new_size, notnull=item['attributes'].get('notnull', False),
            default=item['attributes'].get('sqldefault'))
        if not lost:
            if not writer.ALTER_USING:
                columns_dict[column_name]['command'] = change_type
            elif isinstance(conversion_def, str):
                columns_dict[column_name]['command'] = adapter.struct_alter_column_with_conversion_sql(
                    column_name=column_name, new_sql_type=new_sql_type,
                    conversion_expression=converted,
                    schema_name=schema_name, table_name=table_name)
            else:
                columns_dict[column_name]['command'] = adapter.struct_alter_column_sql(
                    column_name=column_name, new_sql_type=new_sql_type,
                    schema_name=schema_name, table_name=table_name)
            return

        context = f'{schema_name}.{table_name} ({column_name})'
        backup_column_name = f'{column_name}_bck'
        desired_columns = self.ormStructure['root']['schemas'][schema_name]['tables'][table_name]['columns']
        used_names = {name.lower() for name in (*actual_table['columns'], *desired_columns)}
        if actual.get('notnull') or item['attributes'].get('notnull'):
            problem = f'{column_name}: NOT NULL prevents replacing incompatible values'
        elif not self.force:
            problem = 'conversion would lose values'
        elif self.backup and backup_column_name.lower() in used_names:
            problem = f'{column_name}: backup column name already in use'
        else:
            problem = None
        if problem:
            self.record_skipped('lossless_column_conversion', f'{context}: {problem}')
            return

        pre_commands = table_dict.setdefault('pre_commands', [])
        if self.backup:
            backup = adapter.adaptSqlName(backup_column_name)
            pre_commands.extend([
                f'ALTER TABLE {full_table} {adapter.struct_add_column_sql(f"{backup} {old_sql_type}")}',
                f'UPDATE {full_table} SET {backup} = {column}',
            ])
            if 'comments' in adapter.capabilities:
                pre_commands.append(adapter.struct_comment_on_column_sql(
                    schema_name, table_name, backup_column_name, BACKUP_COMMENT))
            check = f'SELECT count(*) FROM {full_table} WHERE {backup} IS NOT NULL AND {column} IS NULL'
            expected = lost
            self._planned_backups[f'{schema_name}.{table_name}.{column_name}'] = {
                'conversion': (f'{oldvalue} -> {newvalue}' if oldvalue != newvalue
                               else f'{old_sql_type} -> {new_sql_type}'),
                'lost_values': lost, 'backup_column': backup_column_name,
                'message': f'{lost} value(s) preserved in {backup_column_name}',
            }
        else:
            check = f'SELECT count(*) FROM {full_table} WHERE {column} IS NULL'
            expected = lost + nulls
        message = f'lost value count changed for {context}'
        if not writer.ALTER_USING:
            # Base procedure: check the lost values before they become NULL.
            # A dialect without transactional DDL stops before any value changes.
            pre_commands.append(writer.count_check_sql(
                f'SELECT count(*) FROM {full_table} WHERE NOT ({exact})', lost, message))
            pre_commands.extend(writer.set_lost_values_null_sql(full_table, column, exact))
            columns_dict[column_name]['command'] = change_type
            if not getattr(adapter, 'supports_atomic_ddl', False):
                self.warnings.append(
                    f'{context}: this dialect commits each DDL statement. The lost value check runs '
                    'before any value changes; a failure after it is not rolled back')
            return
        self.add_post_command(
            schema_name, table_name,
            writer.count_check_sql(check, expected, message))
        columns_dict[column_name]['command'] = adapter.struct_alter_column_with_conversion_sql(
            column_name=column_name, new_sql_type=new_sql_type,
            conversion_expression=f'CASE WHEN {exact} THEN {converted} END',
            schema_name=schema_name, table_name=table_name)

    def changed_index(self, item=None, changed_attribute=None,
                      oldvalue=None, newvalue=None, **kwargs):
        """Handle changes in an index.

        Two cases:
        - Index name changed: if ``ignore_constraint_name`` is True,
          keeps the old name. Otherwise renames or rebuilds per dialect.
        - Index attributes changed: DROP + CREATE with new attributes.

        Args:
            item: Index dictionary.
            changed_attribute: Changed attribute.
            oldvalue: Previous value.
            newvalue: New value.
        """
        table_dict = self.schema_tables(item['schema_name'])[item['table_name']]
        indexes_dict = table_dict['indexes']
        entity_name = item['entity_name']
        previous = self.sqlStructure['root']['schemas'][item['schema_name']][
            'tables'][item['table_name']]['indexes'][entity_name]
        old_name = previous['attributes'].get('index_name') or entity_name
        new_name = item['attributes'].get('index_name') or entity_name
        schema, table = item['schema_name'], item['table_name']
        if changed_attribute == 'opclasses':
            # A nested diff can report several changed keys for one replacement.
            warning = f"Rebuilding index {schema}.{old_name}: opclasses {oldvalue or {}} -> {newvalue or {}}"
            if warning not in self.warnings:
                self.warnings.append(warning)
        if self.ignore_constraint_name:
            new_name = old_name
            if changed_attribute == 'index_name':
                return
        # Decide once from the complete old/new definitions: multiple diff
        # events for one index must not overwrite a rebuild with a mere rename.
        old_attrs = {k: v for k, v in previous['attributes'].items() if k != 'index_name'}
        new_attrs = {k: v for k, v in item['attributes'].items() if k != 'index_name'}
        if old_attrs == new_attrs:
            sql = self.db.adapter.struct_rename_index_sql(schema, table, old_name, new_name)
        else:
            sql = None
        if sql is None:
            replacement = dict(item, attributes=dict(item['attributes'], index_name=new_name))
            sql = (self.db.adapter.struct_drop_index_sql(schema, table, old_name)
                   + '\n' + self.createIndexSql(replacement))
        indexes_dict[entity_name]['command'] = sql

    def changed_relation(self, item=None, changed_attribute=None,
                         oldvalue=None, newvalue=None, **kwargs):
        """Handle changes in a relation (foreign key).

        If only the constraint name changed and ``ignore_constraint_name``
        is True, the change is ignored. Otherwise the FK is recreated
        (DROP + ADD) with new attributes.

        Args:
            item: Relation dictionary.
            changed_attribute: Changed attribute.
            oldvalue: Previous value.
            newvalue: New value.
        """
        table_dict = self.schema_tables(item['schema_name'])[item['table_name']]
        relations_dict = table_dict['relations']
        entity_name = item['entity_name']
        relattr = item['attributes']
        if changed_attribute == 'constraint_name':
            if self.ignore_constraint_name:
                relattr['constraint_name'] = oldvalue
            elif not self.unsupported(
                'drop_constraint', f"foreign key rename on {item['schema_name']}.{item['table_name']}"
            ):
                relations_dict[f'rem_{entity_name}']['command'] = (
                    f"RENAME CONSTRAINT {self.db.adapter.adaptSqlName(oldvalue)} "
                    f"TO {self.db.adapter.adaptSqlName(newvalue)};"
                )
            return

        # Rebuild: DROP old FK + ADD new FK
        if self.unsupported(
            'drop_constraint',
            f"foreign key rebuild on {item['schema_name']}."
            f"{item['table_name']} ({entity_name})"
        ):
            return
        add_sql = self.db.adapter.struct_foreign_key_sql(
            fk_name=relattr['constraint_name'],
            columns=relattr['columns'],
            related_table=relattr['related_table'],
            related_schema=relattr['related_schema'],
            related_columns=relattr['related_columns'],
            on_delete=relattr.get('on_delete'),
            on_update=relattr.get('on_update'),
            deferrable=relattr.get('deferrable'),
            initially_deferred=relattr.get('initially_deferred')
        )
        relations_dict[f'rem_{entity_name}']['command'] = (
            self.db.adapter.struct_drop_constraint_sql(
                constraint_name=relattr['constraint_name'],
                schema_name=item['schema_name'],
                table_name=item['table_name'],
            )
        )
        relations_dict[f'add_{entity_name}']['command'] = f"ADD {add_sql}"

    def changed_constraint(self, item=None, changed_attribute=None,
                           oldvalue=None, newvalue=None, **kwargs):
        """Handle changes in a constraint.

        Logic similar to ``changed_relation``: if only the name changed
        and ``ignore_constraint_name`` is True, it is ignored.
        Otherwise: DROP + ADD with new attributes.

        Args:
            item: Constraint dictionary.
            changed_attribute: Changed attribute.
            oldvalue: Previous value.
            newvalue: New value.
        """
        table_dict = self.schema_tables(item['schema_name'])[item['table_name']]
        constraints_dict = table_dict['constraints']
        entity_name = item['entity_name']
        constraint_attr = item['attributes']

        if changed_attribute == 'constraint_name':
            if self.ignore_constraint_name:
                constraint_attr['constraint_name'] = oldvalue
            elif not self.unsupported(
                'drop_constraint', f"constraint rename on {item['schema_name']}.{item['table_name']}"
            ):
                constraints_dict[f'rem_{entity_name}']['command'] = (
                    f"RENAME CONSTRAINT {self.db.adapter.adaptSqlName(oldvalue)} "
                    f"TO {self.db.adapter.adaptSqlName(newvalue)};"
                )
            return

        if self.unsupported(
            'drop_constraint',
            f"constraint rebuild on {item['schema_name']}."
            f"{item['table_name']} ({entity_name})"
        ):
            return
        add_sql = self.db.adapter.struct_constraint_sql(
            schema_name=item['schema_name'],
            table_name=item['table_name'],
            constraint_name=constraint_attr['constraint_name'],
            constraint_type=item['attributes']['constraint_type'],
            columns=item['attributes'].get('columns'),
            check_clause=item['attributes'].get('check_clause')
        )
        constraints_dict[f'drop_{entity_name}']['command'] = (
            f"DROP CONSTRAINT {self.db.adapter.adaptSqlName(constraint_attr['constraint_name'])}"
        )
        constraints_dict[f'add_{entity_name}']['command'] = f"ADD {add_sql}"

    # -------------------------------------------------------------------
    # REMOVED handlers: entity removal
    # -------------------------------------------------------------------
    # Removal handlers run only when ``removeDisabled`` is False
    # (``allow_removals``). Tables, columns, indexes and foreign keys are
    # removed; constraints, extensions and event triggers are not.
    # Order of the removal statements:
    #   1. foreign keys (``removals['relations']``), before everything else;
    #   2. columns and indexes, with the table commands;
    #   3. tables (``removals['table_commands']``), last.

    def removals(self):
        """Return the removal commands of the database."""
        return self.commands['db']['removals']

    def removed_table(self, item=None, **kwargs):
        """Queue a removed table; ``plan_table_removals`` orders the DROP TABLE commands."""
        self.removals().setdefault('tables', {})[(item['schema_name'], item['table_name'])] = item

    def plan_table_removals(self):
        """Order the DROP TABLE commands of the removed tables.

        A table is dropped after every removed table that references it.
        When the dialect cannot drop a foreign key, a removed table that a
        kept table references is skipped as ``drop_constraint``.
        """
        removals = self.removals()
        pending = dict(removals.get('tables', {}))
        if not pending:
            return
        adapter = self.db.adapter
        if 'drop_constraint' not in adapter.capabilities:
            schemas = self.sqlStructure['root']['schemas']
            for schema_name, schema in schemas.items():
                for table_name, table in schema.get('tables', {}).items():
                    if (schema_name, table_name) in pending:
                        continue
                    for relation in table.get('relations', {}).values():
                        target = (relation['attributes']['related_schema'],
                                  relation['attributes']['related_table'])
                        if target in pending:
                            del pending[target]
                            self.record_skipped(
                                'drop_constraint',
                                f'table removal {target[0]}.{target[1]}: '
                                f'a foreign key of {schema_name}.{table_name} references it')
        commands = removals.setdefault('table_commands', [])
        while pending:
            referenced = {(relation['attributes']['related_schema'], relation['attributes']['related_table'])
                          for key, item in pending.items()
                          for relation in item.get('relations', {}).values()
                          if (relation['attributes']['related_schema'],
                              relation['attributes']['related_table']) != key}
            ready = [key for key in pending if key not in referenced]
            if not ready:
                # Removed tables that reference each other: drop their foreign keys first.
                if 'drop_constraint' in adapter.capabilities:
                    for item in pending.values():
                        for relation in item.get('relations', {}).values():
                            self.removed_relation(item=relation)
                ready = list(pending)
            for key in ready:
                item = pending.pop(key)
                commands.append(f'DROP TABLE {self.tableSqlName(item)};')
                for column in item['columns'].values():
                    if self.serial_sequence(column):
                        commands.append(adapter.writer.drop_serial_sequence_sql(
                            item['schema_name'], item['table_name'], column['entity_name']) + ';')

    def removed_column(self, item=None, **kwargs):
        """Generate the DROP COLUMN command for a removed column.

        This is the only removal handler that generates actual SQL.
        Only called if ``removeDisabled`` is False in the migrator.

        Args:
            item: Column dictionary to remove.
        """
        if item['entity_name'].endswith('_bck') and (
                item['attributes'].get('sqldefault') == BACKUP_DEFAULT
                or item['attributes'].get('comment') == BACKUP_COMMENT
                or self.backup_without_marker(item)):
            return
        table_dict = self.schema_tables(item['schema_name'])[item['table_name']]
        entity_name = item['entity_name']
        table_dict['columns'][entity_name]['command'] = f'DROP COLUMN {self.db.adapter.adaptSqlName(entity_name)}'
        if self.serial_sequence(item):
            self.add_post_command(
                item['schema_name'], item['table_name'],
                self.db.adapter.writer.drop_serial_sequence_sql(
                    item['schema_name'], item['table_name'], entity_name))

    def backup_without_marker(self, item):
        """Return True for a ``<column>_bck`` column on a dialect that stores no backup marker.

        MySQL and SQL Server store no column comment. A ``_bck`` column is
        kept while the table has its original column.
        """
        if 'comments' in self.db.adapter.capabilities or 'lossless_column_conversion' in self.db.adapter.capabilities:
            return False
        table = self.sqlStructure['root']['schemas'][item['schema_name']]['tables'][item['table_name']]
        return item['entity_name'].removesuffix('_bck') in table['columns']

    def removed_index(self, item=None, **kwargs):
        """Generate the DROP INDEX command for a removed index.

        An index that belongs to a constraint is removed with the constraint.
        """
        if item['attributes'].get('constraint_type'):
            return
        name = item['attributes'].get('index_name') or item['entity_name']
        table_dict = self.schema_tables(item['schema_name'])[item['table_name']]
        table_dict['indexes'][item['entity_name']]['command'] = self.db.adapter.struct_drop_index_sql(
            item['schema_name'], item['table_name'], name)

    def removed_relation(self, item=None, **kwargs):
        """Generate the DROP of a removed foreign key, or skip it as ``drop_constraint``."""
        context = f"foreign key removal on {item['schema_name']}.{item['table_name']} ({item['entity_name']})"
        if self.unsupported('drop_constraint', context):
            return
        adapter = self.db.adapter
        schema_name, table_name = item['schema_name'], item['table_name']
        constraint_name = item['attributes'].get('constraint_name') or item['entity_name']
        drop_sql = adapter.struct_drop_constraint_sql(
            constraint_name=constraint_name, schema_name=schema_name, table_name=table_name)
        commands = self.removals().setdefault('relations', [])
        commands.append(f'ALTER TABLE {self.tableSqlName(item)}\n {drop_sql};')
        index_name = adapter.foreign_key_index(schema_name, table_name, constraint_name)
        if index_name:
            commands.append(adapter.struct_drop_index_sql(schema_name, table_name, index_name))

    def removed_constraint(self, item=None, **kwargs):
        """Handler for removed constraints. No-op for safety."""
        pass

    def removed_extension(self, item=None, **kwargs):
        """Handler for removed extensions. No-op for safety."""
        pass

    def removed_event_trigger(self, item=None, **kwargs):
        """Handler for removed event triggers. No-op for safety."""
        pass

    # -------------------------------------------------------------------
    # SQL generation helpers
    # -------------------------------------------------------------------

    def addColumnUniqueConstraint(self, col):
        """Generate the ADD CONSTRAINT UNIQUE command for a column.

        Creates a UNIQUE constraint with hashed name and adds it
        to the table commands.

        Args:
            col: Column dictionary with schema_name, table_name,
                entity_name.
        """
        table_dict = self.schema_tables(col['schema_name'])[col['table_name']]
        columns = [col['entity_name']]
        constraint_name = hashed_name(
            schema=col['schema_name'], table=col['table_name'],
            columns=columns, obj_type='cst'
        )
        sql = self.db.adapter.struct_constraint_sql(
            constraint_type='UNIQUE',
            constraint_name=constraint_name,
            columns=columns,
            schema_name=col['schema_name'],
            table_name=col['table_name']
        )
        constraints_dict = table_dict['constraints']
        constraints_dict[constraint_name] = {
            "command": f'ADD {sql}'
        }

    def serial_sequence(self, col):
        """Return True when the migration manages the sequence of this ``serial`` column."""
        return (col['attributes'].get('dtype') == 'serial'
                and 'serial_sequence' in self.db.adapter.capabilities)

    def columnSql(self, col):
        """Generate the SQL definition of a column for a CREATE TABLE.

        If the column has a UNIQUE constraint, also calls
        ``addColumnUniqueConstraint`` to add the separate constraint.

        Args:
            col: Column dictionary with entity_name and attributes.

        Returns:
            str: SQL column definition (e.g. ``"name" varchar(100) NOT NULL``).
        """
        colattr = col['attributes']
        if colattr.get('unique'):
            self.addColumnUniqueConstraint(col)
        default = colattr.get('sqldefault')
        if self.serial_sequence(col):
            writer = self.db.adapter.writer
            table_dict = self.schema_tables(col['schema_name'])[col['table_name']]
            table_dict.setdefault('pre_commands', []).append(writer.create_serial_sequence_sql(
                col['schema_name'], col['table_name'], col['entity_name']))
            default = writer.serial_default(col['schema_name'], col['table_name'], col['entity_name'])
        return self.db.adapter.columnSqlDefinition(
            col['entity_name'],
            dtype=colattr['dtype'],
            size=colattr.get('size'),
            notnull=colattr.get('notnull', False),
            default=default,
            extra_sql=colattr.get('extra_sql'),
            generated_expression=colattr.get('generated_expression')
        )

    def createIndexSql(self, index_item):
        """Generate the CREATE INDEX command for an index.

        Delegates to the adapter which generates database-specific SQL,
        including options such as method (btree, gin, gist), WITH options,
        tablespace, UNIQUE and WHERE.

        Args:
            index_item: Index dictionary with schema_name, table_name,
                entity_name and attributes.

        Returns:
            str: Complete CREATE INDEX command.
        """
        attributes = index_item.get("attributes", {})
        return self.db.adapter.struct_create_index_sql(
            schema_name=index_item['schema_name'],
            table_name=index_item['table_name'],
            columns=attributes.get("columns"),
            index_name=attributes.get('index_name') or index_item['entity_name'],
            method=attributes.get("method"),
            with_options=attributes.get("with_options"),
            tablespace=attributes.get("tablespace"),
            unique=attributes.get('unique'),
            where=attributes.get('where'),
            **({'opclasses': attributes['opclasses']} if attributes.get('opclasses') else {}),
        )

    def tableSqlName(self, item=None):
        """Generate the fully qualified SQL name of a table (schema.table).

        Uses the adapter's ``adaptSqlName`` to properly quote
        names (e.g. with double quotes for PostgreSQL).

        Args:
            item: Dictionary with schema_name and table_name.

        Returns:
            str: Qualified table name (e.g. ``"myschema"."mytable"``).
        """
        schema_name = item['schema_name']
        table_name = item['table_name']
        return (
            f'{self.db.adapter.adaptSqlName(schema_name)}'
            f'.{self.db.adapter.adaptSqlName(table_name)}'
        )
