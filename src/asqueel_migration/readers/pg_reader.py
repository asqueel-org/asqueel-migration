# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
pg_reader.py - PostgreSQL introspection reader
===============================================

Reads the actual structure of a PostgreSQL database via
``information_schema`` and ``pg_catalog``. The queries are ported from the
legacy adapter and return the normalized row format consumed by the
``process_*`` methods on :class:`BaseReader`.

Error contract (#655): a missing database raises
:class:`NonExistingDbException`; any other connection failure raises
:class:`SqlConnectionException`. Nothing is swallowed — introspection
errors surface to the caller.
"""

from collections import defaultdict

from asqueel_migration.exceptions import (
    NonExistingDbException,
    SqlConnectionException,
)
from asqueel_migration.readers.base_reader import BaseReader

DEFAULT_INDEX_METHOD = 'btree'

PG_TYPES_DICT = {
    'bigint': 'L',
    'boolean': 'B',
    'bytea': 'O',
    'character varying': 'A',
    'character': 'C',
    'date': 'D',
    'double precision': 'R',
    'integer': 'I',
    'jsonb': 'jsonb',
    'money': 'M',
    'numeric': 'N',
    'real': 'R',
    'smallint': 'I',
    'text': 'T',
    'time with time zone': 'HZ',
    'time without time zone': 'H',
    'timestamp with time zone': 'DHZ',
    'timestamp without time zone': 'DH',
    'tsvector': 'TSV',
    'vector': 'VEC',
}

SCHEMA_INFO_SQL = """
    SELECT
        s.schema_name,
        t.table_name,
        c.column_name,
        CASE WHEN c.data_type = 'USER-DEFINED' THEN c.udt_name ELSE c.data_type END AS data_type,
        CASE WHEN c.udt_name = 'vector' THEN (
            SELECT NULLIF(a.atttypmod, -1) FROM pg_catalog.pg_attribute a
            WHERE a.attrelid = format('%%I.%%I', c.table_schema, c.table_name)::regclass
              AND a.attnum = c.ordinal_position
        ) ELSE c.character_maximum_length END,
        c.is_nullable,
        c.column_default,
        c.numeric_precision,
        c.numeric_scale,
        c.is_generated,
        c.generation_expression,
        CASE WHEN c.table_name IS NOT NULL THEN col_description(
            format('%%I.%%I', c.table_schema, c.table_name)::regclass,
            c.ordinal_position
        ) END AS comment,
        CASE WHEN t.table_name IS NOT NULL THEN obj_description(
            format('%%I.%%I', t.table_schema, t.table_name)::regclass,
            'pg_class'
        ) END AS table_comment
    FROM information_schema.schemata s
    LEFT JOIN information_schema.tables t
        ON s.schema_name = t.table_schema
    LEFT JOIN information_schema.columns c
        ON t.table_schema = c.table_schema AND t.table_name = c.table_name
    WHERE s.schema_name = ANY(%s)
    ORDER BY s.schema_name, t.table_name, c.ordinal_position;
"""

PRIMARY_KEY_SQL = """
    SELECT
        tc.constraint_schema AS schema_name,
        tc.table_name AS table_name,
        tc.constraint_name AS constraint_name,
        kcu.column_name AS column_name,
        kcu.ordinal_position AS ordinal_position
    FROM information_schema.table_constraints AS tc
    JOIN information_schema.key_column_usage AS kcu
        ON tc.constraint_name = kcu.constraint_name
        AND tc.constraint_schema = kcu.constraint_schema
        AND tc.table_name = kcu.table_name
    WHERE tc.constraint_type = 'PRIMARY KEY'
        AND tc.constraint_schema = ANY(%s)
    ORDER BY kcu.ordinal_position;
"""

UNIQUE_CONSTRAINT_SQL = """
    SELECT
        tc.constraint_schema AS schema_name,
        tc.table_name AS table_name,
        tc.constraint_name AS constraint_name,
        kcu.column_name AS column_name,
        kcu.ordinal_position AS ordinal_position
    FROM information_schema.table_constraints AS tc
    JOIN information_schema.key_column_usage AS kcu
        ON tc.constraint_name = kcu.constraint_name
        AND tc.constraint_schema = kcu.constraint_schema
        AND tc.table_name = kcu.table_name
    WHERE tc.constraint_type = 'UNIQUE'
        AND tc.constraint_schema = ANY(%s)
    ORDER BY tc.constraint_name, kcu.ordinal_position;
"""

FOREIGN_KEY_SQL = """
    SELECT DISTINCT
        nsp1.nspname AS schema_name,
        cls1.relname AS table_name,
        con.conname AS constraint_name,
        att1.attname AS column_name,
        fk.ord AS ord,
        CASE con.confupdtype
            WHEN 'a' THEN 'NO ACTION'
            WHEN 'r' THEN 'RESTRICT'
            WHEN 'c' THEN 'CASCADE'
            WHEN 'n' THEN 'SET NULL'
            WHEN 'd' THEN 'SET DEFAULT'
        END AS on_update,
        CASE con.confdeltype
            WHEN 'a' THEN 'NO ACTION'
            WHEN 'r' THEN 'RESTRICT'
            WHEN 'c' THEN 'CASCADE'
            WHEN 'n' THEN 'SET NULL'
            WHEN 'd' THEN 'SET DEFAULT'
        END AS on_delete,
        nsp2.nspname AS related_schema,
        cls2.relname AS related_table,
        att2.attname AS related_column,
        CASE con.condeferrable WHEN TRUE THEN 'YES' ELSE 'NO' END AS deferrable,
        CASE con.condeferred WHEN TRUE THEN 'YES' ELSE 'NO' END AS initially_deferred
    FROM pg_constraint con
    JOIN pg_class cls1 ON cls1.oid = con.conrelid
    JOIN pg_namespace nsp1 ON nsp1.oid = cls1.relnamespace
    JOIN LATERAL UNNEST(con.conkey) WITH ORDINALITY AS fk(colnum, ord) ON TRUE
    JOIN pg_attribute att1 ON att1.attnum = fk.colnum AND att1.attrelid = con.conrelid
    JOIN pg_class cls2 ON cls2.oid = con.confrelid
    JOIN pg_namespace nsp2 ON nsp2.oid = cls2.relnamespace
    JOIN LATERAL UNNEST(con.confkey) WITH ORDINALITY AS ref(colnum, ord) ON fk.ord = ref.ord
    JOIN pg_attribute att2 ON att2.attnum = ref.colnum AND att2.attrelid = con.confrelid
    WHERE con.contype = 'f'
        AND nsp1.nspname = ANY(%s)
    ORDER BY con.conname, ord;
"""

CHECK_CONSTRAINT_SQL = """
    SELECT
        nsp.nspname AS schema_name,
        cls.relname AS table_name,
        con.conname AS constraint_name,
        pg_get_expr(con.conbin, con.conrelid) AS check_clause
    FROM pg_constraint con
    JOIN pg_class cls ON cls.oid = con.conrelid
    JOIN pg_namespace nsp ON nsp.oid = cls.relnamespace
    WHERE con.contype = 'c'
        AND nsp.nspname = ANY(%s)
    ORDER BY con.conname;
"""

INDEXES_SQL = """
    SELECT
        n.nspname AS schema_name,
        t.relname AS table_name,
        i.relname AS index_name,
        a.attname AS column_name,
        ix.indisunique AS is_unique,
        ix.indoption[pos.n] & 1 AS desc_order,
        am.amname AS index_method,
        spc.spcname AS tablespace,
        pg_get_expr(ix.indpred, t.oid) AS where_clause,
        i.reloptions AS with_options,
        pos.n AS ordinal_position,
        con.contype AS constraint_type,
        ix.indexprs IS NOT NULL AS expressions,
        ns.nspname, opc.opcname, opc.opcdefault, pg_opclass_is_visible(opc.oid)
    FROM pg_class t
    JOIN pg_index ix ON t.oid = ix.indrelid
    JOIN pg_class i ON i.oid = ix.indexrelid
    JOIN pg_am am ON i.relam = am.oid
    CROSS JOIN LATERAL generate_subscripts(ix.indkey, 1) AS pos(n)
    JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = ix.indkey[pos.n]
    LEFT JOIN pg_opclass opc ON opc.oid = ix.indclass[pos.n]
    LEFT JOIN pg_namespace ns ON ns.oid = opc.opcnamespace
    JOIN pg_namespace n ON t.relnamespace = n.oid
    LEFT JOIN pg_tablespace spc ON i.reltablespace = spc.oid
    LEFT JOIN pg_constraint con ON con.conindid = i.oid
    WHERE t.relkind = 'r'
        AND n.nspname = ANY(%s)
    ORDER BY n.nspname, t.relname, i.relname, ordinal_position;
"""

EXTENSIONS_SQL = """
    SELECT
        e.extname AS extension_name,
        e.extversion AS version,
        e.extrelocatable AS relocatable,
        e.extconfig AS config_tables,
        e.extcondition AS conditions,
        n.nspname AS schema_name
    FROM pg_extension e
    JOIN pg_namespace n ON e.extnamespace = n.oid
    ORDER BY e.extname;
"""

EVENT_TRIGGERS_SQL = """
    SELECT
        evtname AS trigger_name,
        evtevent AS event,
        evtowner::regrole AS owner,
        obj_description(oid, 'pg_event_trigger') AS description,
        evtfoid::regprocedure AS function_name,
        evtenabled AS enabled_state,
        evttags AS event_tags
    FROM pg_event_trigger
    ORDER BY trigger_name;
"""


class PgReader(BaseReader):
    """PostgreSQL introspection reader.

    Implements the per-dialect hooks of :class:`BaseReader` with queries
    ported from the legacy adapter.

    Args:
        connection_params: a psycopg kwargs dict
            (``{"dbname": "mydb", "user": "postgres", "host": "localhost"}``)
            or a DSN string (``"postgresql://user:pass@host/dbname"``).
    """

    reads_generated_expressions = True

    def __init__(self, connection_params=None, *, connection=None):
        super().__init__(connection_params)
        self.index_opclasses = {}
        self._borrowed = connection
        self._conn = None

    def dbname(self):
        """Return the database name (used for exception messages)."""
        if isinstance(self.connection_params, dict):
            return self.connection_params.get('dbname')
        return self.connection_params

    def connect(self):
        """Open a psycopg connection with the #655 error taxonomy.

        A missing database raises :class:`NonExistingDbException`; any
        other connection failure raises :class:`SqlConnectionException`.
        """
        if self._borrowed is not None:
            self._conn = self._borrowed
            return
        import psycopg  # optional dependency (postgresql extra)
        try:
            if isinstance(self.connection_params, str):
                self._conn = psycopg.connect(self.connection_params)
            else:
                self._conn = psycopg.connect(**self.connection_params)
        except psycopg.OperationalError as error:
            if 'does not exist' in str(error).lower():
                raise NonExistingDbException(self.dbname()) from error
            raise SqlConnectionException(
                self.dbname(), original_error=error
            ) from error

    def close(self):
        """Close the database connection if open."""
        if self._conn and self._borrowed is None:
            self._conn.close()
            self._conn = None

    def _fetch(self, sql, params=None):
        """Execute a query and return the rows as tuples."""
        with self._conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall()

    def fetch_base_structure(self, schemas):
        columns = []
        for row in self._fetch(SCHEMA_INFO_SQL, (list(schemas),)):
            (schema_name, table_name, column_name, data_type,
             char_max_length, is_nullable, column_default,
             numeric_precision, numeric_scale,
             is_generated, generation_expression,
             comment, table_comment) = row
            col = {
                '_pg_schema_name': schema_name,
                '_pg_table_name': table_name,
                'name': column_name,
                'dtype': data_type,
                'length': char_max_length,
                '_pg_is_nullable': is_nullable,
                'sqldefault': column_default,
                '_pg_numeric_precision': numeric_precision,
                '_pg_numeric_scale': numeric_scale,
                'comment': comment,
                '_pg_table_comment': table_comment,
                'generated_expression': generation_expression if is_generated == 'ALWAYS' else None,
            }
            if col['sqldefault'] and col['sqldefault'].startswith('nextval('):
                col['_pg_default'] = col.pop('sqldefault')
            if data_type == 'citext':
                col['sql_type'] = 'citext'
            dtype = col['dtype'] = PG_TYPES_DICT.get(col['dtype'], 'T')
            if dtype == 'N':
                precision = col.pop('_pg_numeric_precision', None)
                scale = col.pop('_pg_numeric_scale', None)
                if precision is not None and scale is not None:
                    col['size'] = f"{precision},{scale}"
                elif precision is not None:
                    col['size'] = f"{precision}"
            elif dtype == 'A':
                size = col.pop('length', None)
                if size:
                    col['size'] = f"0:{size}"
                else:
                    dtype = col['dtype'] = 'T'
            elif dtype in ('C', 'VEC'):
                size = col.pop('length', None)
                if size is not None:
                    col['size'] = str(size)
            if col.get('_pg_default'):
                if dtype == 'L':
                    col['dtype'] = 'serial'
                elif data_type == 'integer':
                    col['dtype'] = 'serial4'
            columns.append(col)
        return columns

    def same_generated_expression(self, schema_name, table_name, wanted, stored):
        """Return True if PostgreSQL plans the two expressions to the same output.

        PostgreSQL stores the expression deparsed, with casts and
        parentheses. Its planner normalizes both without executing the
        SELECT or changing the schema; an expression it rejects differs.
        """
        import psycopg  # optional dependency (postgresql extra)
        target = f'{self.quote_identifier(schema_name)}.{self.quote_identifier(table_name)}'
        self.connect()
        try:
            plan = self._fetch(
                'EXPLAIN (VERBOSE, FORMAT JSON, COSTS OFF) '
                f'SELECT ({wanted}), ({stored}) FROM {target}'
            )[0][0]
        except psycopg.Error:
            return False
        finally:
            self.close()
        output = plan[0]['Plan']['Output']
        return len(output) == 2 and output[0] == output[1]

    def fetch_constraints(self, schemas):
        constraints = defaultdict(lambda: defaultdict(dict))
        for row in self._fetch(PRIMARY_KEY_SQL, (list(schemas),)):
            schema_name, table_name, constraint_name, column_name, _ = row
            table_key = (schema_name, table_name)
            if "PRIMARY KEY" not in constraints[table_key]:
                constraints[table_key]["PRIMARY KEY"] = {
                    "constraint_name": constraint_name,
                    "constraint_type": "PRIMARY KEY",
                    "columns": [],
                }
            constraints[table_key]["PRIMARY KEY"]["columns"].append(column_name)

        for row in self._fetch(UNIQUE_CONSTRAINT_SQL, (list(schemas),)):
            schema_name, table_name, constraint_name, column_name, _ = row
            table_key = (schema_name, table_name)
            if constraint_name not in constraints[table_key]["UNIQUE"]:
                constraints[table_key]["UNIQUE"][constraint_name] = {
                    "constraint_name": constraint_name,
                    "constraint_type": "UNIQUE",
                    "columns": [],
                }
            constraints[table_key]["UNIQUE"][constraint_name]["columns"].append(column_name)

        for row in self._fetch(FOREIGN_KEY_SQL, (list(schemas),)):
            (schema_name, table_name, constraint_name, column_name, _ord,
             on_update, on_delete, related_schema, related_table,
             related_column, deferrable, initially_deferred) = row
            table_key = (schema_name, table_name)
            if constraint_name not in constraints[table_key]["FOREIGN KEY"]:
                constraints[table_key]["FOREIGN KEY"][constraint_name] = {
                    "constraint_name": constraint_name,
                    "constraint_type": "FOREIGN KEY",
                    "columns": [],
                    "on_update": on_update,
                    "on_delete": on_delete,
                    "related_schema": related_schema,
                    "related_table": related_table,
                    "deferrable": deferrable == "YES",
                    "initially_deferred": initially_deferred == "YES",
                    "related_columns": [],
                }
            fk = constraints[table_key]["FOREIGN KEY"][constraint_name]
            fk["columns"].append(column_name)
            fk["related_columns"].append(related_column)

        for row in self._fetch(CHECK_CONSTRAINT_SQL, (list(schemas),)):
            schema_name, table_name, constraint_name, check_clause = row
            table_key = (schema_name, table_name)
            constraints[table_key]["CHECK"][constraint_name] = {
                "constraint_name": constraint_name,
                "constraint_type": "CHECK",
                "check_clause": check_clause,
            }
        return constraints

    def fetch_indexes(self, schemas):
        self.index_opclasses.clear()
        indexes = defaultdict(dict)
        for row in self._fetch(INDEXES_SQL, (list(schemas),)):
            (schema_name, table_name, index_name, column_name, is_unique,
             desc_order, index_method, tablespace, where_clause,
             with_options, _ordinal_position, constraint_type, expressions,
             namespace, opclass, default_class, visible) = row
            table_key = (schema_name, table_name)
            if index_name not in indexes[table_key]:
                indexes[table_key][index_name] = {
                    "unique": is_unique,
                    "method": index_method if index_method != DEFAULT_INDEX_METHOD else None,
                    "tablespace": tablespace,
                    "where": where_clause,
                    "with_options": {},
                    "columns": {},
                    "constraint_type": constraint_type,
                    "expressions": expressions,
                }
            sort_order = "DESC" if desc_order else None
            indexes[table_key][index_name]["columns"][column_name] = sort_order
            if opclass:
                qualified = f"{namespace}.{opclass}"
                canonical = opclass if visible else qualified
                key = (schema_name, table_name, index_name, column_name)
                self.index_opclasses[key] = (qualified, canonical)
                if not default_class:
                    indexes[table_key][index_name].setdefault("opclasses", {})[column_name] = canonical
            if with_options:
                for option in with_options:
                    key, value = option.split('=')
                    indexes[table_key][index_name]["with_options"][key.strip()] = value.strip()
        return indexes

    def fetch_programs(self, schemas):
        """Read ordinary functions and user triggers, excluding extension members."""
        functions = self._fetch("""
            SELECT n.nspname, p.proname, oidvectortypes(p.proargtypes),
                   pg_get_function_arguments(p.oid), pg_get_function_result(p.oid),
                   l.lanname, p.prosrc, p.provolatile, p.prosecdef
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            JOIN pg_language l ON l.oid=p.prolang
            WHERE n.nspname=ANY(%s) AND p.prokind='f' AND l.lanname IN ('sql','plpgsql')
              AND p.proconfig IS NULL AND NOT p.proisstrict AND NOT p.proleakproof
              AND p.proparallel='u' AND p.procost=100 AND (NOT p.proretset OR p.prorows=1000)
              AND p.prosrc <> '' AND NOT EXISTS (
                SELECT FROM pg_depend d WHERE d.classid='pg_proc'::regclass
                AND d.objid=p.oid AND d.deptype='e')
            ORDER BY 1,2,3
        """, (list(schemas),))
        triggers = self._fetch("""
            SELECT n.nspname, c.relname, t.tgname, t.tgtype, f.nspname, p.proname,
                   t.tgenabled, t.tgargs, CASE WHEN t.tgqual IS NOT NULL
                        THEN pg_get_triggerdef(t.oid, true) END
            FROM pg_trigger t JOIN pg_proc p ON p.oid=t.tgfoid
            JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_namespace f ON f.oid=p.pronamespace
            WHERE n.nspname=ANY(%s) AND NOT t.tgisinternal AND t.tgconstraint=0
              AND t.tgparentid=0 AND t.tgattr=''::int2vector AND t.tgtype & 64=0
              AND t.tgoldtable IS NULL AND t.tgnewtable IS NULL
              AND NOT EXISTS (SELECT FROM pg_depend d WHERE d.classid='pg_trigger'::regclass
                              AND d.objid=t.oid AND d.deptype='e')
            ORDER BY 1,2,3
        """, (list(schemas),))
        return functions, triggers

    def process_programs(self, data, **kwargs):
        from ..structures import new_function_item, new_schema_item, new_trigger_item
        functions, triggers = data
        for schema, name, identity, args, result, lang, body, volatility, definer in functions:
            item = new_function_item(schema, name, {
                'identity_arguments': identity, 'arguments': args, 'return_type': result, 'language': lang,
                'body': body, 'volatility': {'i': 'IMMUTABLE', 's': 'STABLE', 'v': 'VOLATILE'}[volatility],
                'security': 'DEFINER' if definer else 'INVOKER'})
            owner = self.json_schemas.setdefault(schema, new_schema_item(schema))
            owner.setdefault('functions', {})[item['entity_name']] = item
        for schema, table, name, flags, namespace, function, enabled, args, definition in triggers:
            owner = self.json_schemas.get(schema, {}).get('tables', {}).get(table)
            if owner is None:
                continue
            events = ((4, 'INSERT'), (8, 'DELETE'), (16, 'UPDATE'), (32, 'TRUNCATE'))
            attrs = {'timing': 'BEFORE' if flags & 2 else 'AFTER',
                     'for_each': 'ROW' if flags & 1 else 'STATEMENT',
                     'events': [event for bit, event in events if flags & bit],
                     'function_schema': namespace, 'function_name': function, 'enabled': enabled,
                     'arguments': bytes(args).decode().split('\x00')[:-1]}
            if definition:
                attrs['condition'] = definition.split(' WHEN (', 1)[1].rsplit(') EXECUTE ', 1)[0]
            owner.setdefault('triggers', {})[name] = new_trigger_item(schema, table, name, attrs)

    def fetch_extensions(self):
        extensions = {}
        for row in self._fetch(EXTENSIONS_SQL, ()):
            (extension_name, version, relocatable,
             config_tables, conditions, schema_name) = row
            extensions[extension_name] = {
                "version": version,
                "relocatable": relocatable,
                "config_tables": config_tables or [],
                "conditions": conditions or [],
                "schema_name": schema_name,
            }
        return extensions

    def fetch_event_triggers(self):
        event_triggers = {}
        for row in self._fetch(EVENT_TRIGGERS_SQL, ()):
            (trigger_name, event, owner, description,
             function_name, enabled_state, event_tags) = row
            event_triggers[trigger_name] = {
                "event": event,
                "owner": owner,
                "description": description,
                "function_name": function_name,
                "enabled_state": enabled_state,
                "event_tags": event_tags or [],
            }
        return event_triggers

    def is_empty_column(self, schema_name, table_name, column_name):
        """Return True if the column contains only NULL values."""
        sql = f'''
            SELECT COUNT(*) = 0 AS is_empty
            FROM {self.quote_identifier(schema_name)}.{self.quote_identifier(table_name)}
            WHERE {self.quote_identifier(column_name)} IS NOT NULL
        '''
        try:
            self.connect()
            rows = self._fetch(sql)
            return rows[0][0] if rows else False
        finally:
            self.close()
