# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
pg_writer.py - Generatore SQL per PostgreSQL
==============================================

Genera frammenti e comandi SQL specifici per PostgreSQL.

Questo writer sostituisce i metodi di generazione SQL (``columnSqlDefinition``,
``struct_constraint_sql``, ``struct_foreign_key_sql``, ecc.) che erano
negli adapter di Genropy.

Mappatura dtype -> tipo SQL PostgreSQL
---------------------------------------

La mappa ``REV_TYPES_DICT`` replica la ``revTypesDict`` dell'adapter
PostgreSQL legacy (nomi lunghi: ``character varying``, non ``varchar``,
perche' sono gli stessi che l'introspezione restituisce)::

    T/X/Z/P -> text          A -> character varying(max)
    C  -> character(size)    N -> numeric(precision,scale)
    I  -> integer            L -> bigint          R -> real
    B  -> boolean            D -> date            DT -> interval
    DH -> timestamp without time zone
    DHZ -> timestamp with time zone
    H  -> time without time zone
    HZ -> time with time zone
    M  -> money   O -> bytea   TSV -> tsvector   VEC -> vector or vector(size)
    serial -> serial8
    serial4 -> serial4
"""

from asqueel_migration.structures import validate_opclasses, vector_dimension
from asqueel_migration.writers.base_writer import BaseWriter

# Mappatura dtype normalizzato -> tipo SQL PostgreSQL (legacy revTypesDict)
REV_TYPES_DICT = {
    'A': 'character varying',
    'B': 'boolean',
    'C': 'character',
    'D': 'date',
    'DH': 'timestamp without time zone',
    'DHZ': 'timestamp with time zone',
    'DT': 'interval',
    'H': 'time without time zone',
    'HZ': 'time with time zone',
    'I': 'integer',
    'L': 'bigint',
    'M': 'money',
    'N': 'numeric',
    'O': 'bytea',
    'P': 'text',
    'R': 'real',
    'T': 'text',
    'TSV': 'tsvector',
    'VEC': 'vector',
    'X': 'text',
    'Z': 'text',
    'jsonb': 'jsonb',
    'serial': 'serial8',
    'serial4': 'serial4',
}

# Conversioni semplici condivise (legacy base adapter TYPE_CONVERSIONS).
# Chiave: (old_dtype, new_dtype)
# Valore: None/True = ALTER TYPE diretto, str = espressione USING
BASE_TYPE_CONVERSIONS = {
    # Simple text conversions (no USING needed)
    ('A', 'T'): None,
    ('A', 'C'): None,
    ('A', 'X'): None,
    ('A', 'Z'): None,
    ('A', 'P'): None,
    ('T', 'A'): None,
    ('T', 'C'): None,
    ('T', 'X'): None,
    ('T', 'Z'): None,
    ('T', 'P'): None,
    ('C', 'A'): None,
    ('C', 'T'): None,
    ('C', 'X'): None,
    ('C', 'Z'): None,
    ('C', 'P'): None,

    # Simple numeric conversions
    ('I', 'L'): None,
    ('I', 'N'): None,
    ('B', 'I'): None,
    ('N', 'I'): None,
    ('N', 'L'): None,
    ('N', 'R'): None,
    ('L', 'I'): None,
    ('L', 'N'): None,
    ('L', 'R'): None,

    # Simple date/time conversions
    ('D', 'DH'): None,
    ('D', 'DHZ'): None,
    ('DH', 'D'): None,
    ('DH', 'DHZ'): None,
    ('DHZ', 'D'): None,
    ('DHZ', 'DH'): None,
}

# Conversioni PostgreSQL con clausola USING (legacy PG adapter).
# I valori non conformi al pattern diventano NULL.
PG_TYPE_CONVERSIONS: dict[tuple[str, str], str | bool | None] = {
    **BASE_TYPE_CONVERSIONS,

    # PostgreSQL-specific text -> timestamp conversions
    ('T', 'DH'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}' THEN {column_name}::timestamp ELSE NULL END",
    ('T', 'DHZ'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}' THEN {column_name}::timestamp with time zone ELSE NULL END",
    ('A', 'DH'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}' THEN {column_name}::timestamp ELSE NULL END",
    ('A', 'DHZ'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}' THEN {column_name}::timestamp with time zone ELSE NULL END",

    # Text -> Date
    ('T', 'D'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}' THEN {column_name}::date ELSE NULL END",
    ('A', 'D'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}' THEN {column_name}::date ELSE NULL END",
    ('C', 'D'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN TRIM({column_name}) ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}' THEN TRIM({column_name})::date ELSE NULL END",

    # Text -> Time
    ('T', 'H'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^[0-9]{{2}}:[0-9]{{2}}' THEN {column_name}::time ELSE NULL END",
    ('A', 'H'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^[0-9]{{2}}:[0-9]{{2}}' THEN {column_name}::time ELSE NULL END",

    # Text -> Numeric
    ('T', 'N'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^-?[0-9]+(\\.[0-9]+)?$' THEN {column_name}::numeric ELSE NULL END",
    ('A', 'N'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^-?[0-9]+(\\.[0-9]+)?$' THEN {column_name}::numeric ELSE NULL END",
    ('C', 'N'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN TRIM({column_name}) ~ '^-?[0-9]+(\\.[0-9]+)?$' THEN TRIM({column_name})::numeric ELSE NULL END",

    # Text -> Integer
    ('T', 'I'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^-?[0-9]+$' THEN {column_name}::integer ELSE NULL END",
    ('A', 'I'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^-?[0-9]+$' THEN {column_name}::integer ELSE NULL END",
    ('C', 'I'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN TRIM({column_name}) ~ '^-?[0-9]+$' THEN TRIM({column_name})::integer ELSE NULL END",

    # Text -> BigInt
    ('T', 'L'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^-?[0-9]+$' THEN {column_name}::bigint ELSE NULL END",
    ('A', 'L'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN {column_name} ~ '^-?[0-9]+$' THEN {column_name}::bigint ELSE NULL END",
    ('C', 'L'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN TRIM({column_name}) ~ '^-?[0-9]+$' THEN TRIM({column_name})::bigint ELSE NULL END",

    # Text -> Boolean (non-matching values become NULL)
    ('T', 'B'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN LOWER({column_name}) IN ('true', 't', 'yes', 'y', '1') THEN TRUE WHEN LOWER({column_name}) IN ('false', 'f', 'no', 'n', '0', '') THEN FALSE ELSE NULL END",
    ('A', 'B'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN LOWER({column_name}) IN ('true', 't', 'yes', 'y', '1') THEN TRUE WHEN LOWER({column_name}) IN ('false', 'f', 'no', 'n', '0', '') THEN FALSE ELSE NULL END",
    ('C', 'B'): "CASE WHEN {column_name} IS NULL THEN NULL WHEN LOWER(TRIM({column_name})) IN ('true', 't', 'yes', 'y', '1') THEN TRUE WHEN LOWER(TRIM({column_name})) IN ('false', 'f', 'no', 'n', '0', '') THEN FALSE ELSE NULL END",

    # Real -> Integer (with rounding)
    ('R', 'I'): "CASE WHEN {column_name} IS NULL THEN NULL ELSE ROUND({column_name})::integer END",
    ('R', 'L'): "CASE WHEN {column_name} IS NULL THEN NULL ELSE ROUND({column_name})::bigint END",
}


class PgWriter(BaseWriter):
    """Writer di generazione SQL per PostgreSQL.

    Genera frammenti SQL conformi alla sintassi PostgreSQL.

    Args:
        connection_params: Parametri di connessione psycopg per l'esecuzione
            diretta. Se None, il writer genera solo SQL senza eseguirlo.
    """

    TYPE_CONVERSIONS = PG_TYPE_CONVERSIONS

    # PostgreSQL supports the full capability vocabulary (see BaseWriter).
    ALTER_USING = True

    CAPABILITIES = frozenset({
        'extensions', 'event_triggers', 'functions', 'triggers', 'comments', 'serial4', 'vector',
        'foreign_keys', 'table_constraints', 'fk_deferrable',
        'index_where', 'index_method', 'index_tablespace',
        'index_opclasses', 'index_with_options', 'alter_column_type', 'drop_constraint',
        'add_constraint', 'conversion_loss_rule',
    })

    def __init__(self, connection_params=None):
        self.connection_params = connection_params

    @staticmethod
    def _program_literal(text):
        return "E'" + text.replace('\\', '\\\\').replace("'", "''") + "'"

    def _function_name(self, item):
        attrs = item['attributes']
        signature = attrs.get('identity_arguments', attrs['arguments'])
        name = item['entity_name'].removesuffix(f'({signature})')
        return self.quote_identifier(item['schema_name']) + '.' + self.quote_identifier(name)

    def create_function_sql(self, item, *, replace=False):
        a = item['attributes']
        verb = 'CREATE OR REPLACE' if replace else 'CREATE'
        return (f"{verb} FUNCTION {self._function_name(item)}({a['arguments']}) "
                f"RETURNS {a['return_type']} LANGUAGE {self.quote_identifier(a['language'])} "
                f"{a['volatility']} SECURITY {a['security']} AS {self._program_literal(a['body'])};")

    def alter_function_sql(self, item):
        a = item['attributes']
        signature = a.get('identity_arguments', a['arguments'])
        return (f"ALTER FUNCTION {self._function_name(item)}({signature}) "
                f"{a['volatility']} SECURITY {a['security']};")

    def drop_function_sql(self, item):
        a = item['attributes']
        signature = a.get('identity_arguments', a['arguments'])
        return f"DROP FUNCTION {self._function_name(item)}({signature});"

    def drop_trigger_sql(self, item):
        q = self.quote_identifier
        return f"DROP TRIGGER {q(item['entity_name'])} ON {q(item['schema_name'])}.{q(item['table_name'])};"

    def create_trigger_sql(self, item):
        q = self.quote_identifier
        a = item['attributes']
        name = q(item['entity_name'])
        target = q(item['schema_name']) + '.' + q(item['table_name'])
        function = q(a['function_schema']) + '.' + q(a['function_name'])
        events = ' OR '.join(a['events'])
        args = ', '.join(self._program_literal(arg) for arg in a['arguments'])
        when = f" WHEN ({a['condition']})" if a.get('condition') else ''
        sql = (f"CREATE TRIGGER {name} {a['timing']} {events} ON {target} "
               f"FOR EACH {a['for_each']}{when} EXECUTE FUNCTION {function}({args});")
        if a['enabled'] != 'O':
            mode = {'D': 'DISABLE', 'A': 'ENABLE ALWAYS', 'R': 'ENABLE REPLICA'}[a['enabled']]
            sql += f'\nALTER TABLE {target} {mode} TRIGGER {name};'
        return sql

    def column_sql_type(self, dtype, size=None):
        """Restituisce il tipo SQL PostgreSQL per un dtype.

        Args:
            dtype: Tipo dtype normalizzato.
            size: Size della colonna.

        Returns:
            str: Tipo SQL PostgreSQL.
        """
        if dtype == 'VEC':
            dimension = vector_dimension(size)
            return f'vector({dimension})' if dimension else 'vector'
        if dtype != 'N' and size:
            if ':' in size:
                size = size.split(':')[1]
                dtype = 'A'
            else:
                dtype = 'C'
        if size:
            return f'{REV_TYPES_DICT[dtype]}({size})'
        return REV_TYPES_DICT[dtype]

    def column_sql_definition(self, column_name, dtype, size=None,
                              notnull=False, default=None,
                              extra_sql=None, generated_expression=None):
        """Genera la definizione SQL completa di una colonna PostgreSQL.

        Args:
            column_name: Nome della colonna.
            dtype: Tipo dtype normalizzato.
            size: Size della colonna.
            notnull: Se True o stringa non vuota, aggiunge NOT NULL.
            default: Valore default SQL.
            extra_sql: SQL aggiuntivo.
            generated_expression: Espressione per colonne GENERATED ALWAYS.

        Returns:
            str: Definizione SQL della colonna.
        """
        sql_type = self.column_sql_type(dtype, size)
        parts = [f'{self.quote_identifier(column_name)} {sql_type}']

        if generated_expression:
            parts.append(f'GENERATED ALWAYS AS ({generated_expression}) STORED')
        else:
            if default:
                parts.append(f'DEFAULT {default}')
            if notnull:
                parts.append('NOT NULL')
        if extra_sql:
            parts.append(extra_sql)

        return ' '.join(parts)

    def table_fullname(self, schema_name, table_name):
        """Genera il nome completo quotato della tabella.

        Args:
            schema_name: Nome dello schema.
            table_name: Nome della tabella.

        Returns:
            str: ``"schema"."table"``
        """
        return f'{self.quote_identifier(schema_name)}.{self.quote_identifier(table_name)}'

    def create_db_sql(self, dbname, encoding='UNICODE'):
        """Genera CREATE DATABASE.

        Args:
            dbname: Nome del database.
            encoding: Encoding.

        Returns:
            str: Comando SQL.
        """
        return f"CREATE DATABASE {self.quote_identifier(dbname)} ENCODING '{encoding}';"

    def create_schema_sql(self, schema_name):
        """Genera CREATE SCHEMA.

        Args:
            schema_name: Nome dello schema.

        Returns:
            str: Comando SQL.
        """
        return f'CREATE SCHEMA {self.quote_identifier(schema_name)};'

    def alter_column_sql(self, column_name, new_sql_type):
        """Genera ALTER COLUMN TYPE (senza USING).

        Args:
            column_name: Nome della colonna.
            new_sql_type: Nuovo tipo SQL.

        Returns:
            str: Frammento SQL.
        """
        return f'ALTER COLUMN {self.quote_identifier(column_name)} TYPE {new_sql_type}'

    def alter_column_with_conversion_sql(self, column_name, new_sql_type,
                                         conversion_expression):
        """Genera ALTER COLUMN TYPE con USING.

        Args:
            column_name: Nome della colonna.
            new_sql_type: Nuovo tipo SQL.
            conversion_expression: Espressione di conversione.

        Returns:
            str: Frammento SQL con clausola USING.
        """
        return (
            f'ALTER COLUMN {self.quote_identifier(column_name)} TYPE {new_sql_type} '
            f'USING {conversion_expression}'
        )

    def add_not_null_sql(self, column_name):
        """Genera ALTER COLUMN SET NOT NULL.

        Args:
            column_name: Nome della colonna.

        Returns:
            str: Frammento SQL.
        """
        return f'ALTER COLUMN {self.quote_identifier(column_name)} SET NOT NULL'

    def drop_not_null_sql(self, column_name):
        """Genera ALTER COLUMN DROP NOT NULL.

        Args:
            column_name: Nome della colonna.

        Returns:
            str: Frammento SQL.
        """
        return f'ALTER COLUMN {self.quote_identifier(column_name)} DROP NOT NULL'

    def constraint_sql(self, constraint_name, constraint_type, columns=None,
                       check_clause=None):
        """Genera la definizione di un CONSTRAINT.

        Args:
            constraint_name: Nome del constraint.
            constraint_type: "UNIQUE" o "CHECK".
            columns: Lista colonne (per UNIQUE).
            check_clause: Clausola (per CHECK).

        Returns:
            str: Definizione SQL del constraint.
        """
        if constraint_type == "UNIQUE":
            columns_str = ', '.join(self.quote_identifier(col) for col in columns)
            return f'CONSTRAINT {self.quote_identifier(constraint_name)} UNIQUE ({columns_str})'
        elif constraint_type == "CHECK":
            return f'CONSTRAINT {self.quote_identifier(constraint_name)} CHECK ({check_clause})'
        raise ValueError(f"Unsupported constraint type: {constraint_type}")

    def drop_constraint_sql(self, constraint_name):
        """Genera DROP CONSTRAINT IF EXISTS.

        Args:
            constraint_name: Nome del constraint.

        Returns:
            str: Frammento SQL.
        """
        return f'DROP CONSTRAINT IF EXISTS {self.quote_identifier(constraint_name)}'

    def foreign_key_sql(self, fk_name, columns, related_table, related_schema,
                        related_columns, on_delete=None, on_update=None,
                        deferrable=False, initially_deferred=False):
        """Genera la definizione di una FOREIGN KEY.

        Args:
            fk_name: Nome del constraint FK.
            columns: Colonne sorgente.
            related_table: Tabella target.
            related_schema: Schema target.
            related_columns: Colonne target.
            on_delete: Azione ON DELETE.
            on_update: Azione ON UPDATE.
            deferrable: Se True, FK deferrable.
            initially_deferred: Se True, FK initially deferred.

        Returns:
            str: Definizione SQL completa della FK.
        """
        columns_str = ', '.join(self.quote_identifier(col) for col in columns)
        related_columns_str = ', '.join(self.quote_identifier(col) for col in related_columns)
        on_delete_str = f" ON DELETE {on_delete}" if on_delete else ""
        on_update_str = f" ON UPDATE {on_update}" if on_update else ""
        deferrable_str = " DEFERRABLE" if deferrable else ""
        initially_deferred_str = (
            " INITIALLY DEFERRED" if deferrable and initially_deferred else ""
        )
        return (
            f'CONSTRAINT {self.quote_identifier(fk_name)} FOREIGN KEY ({columns_str}) '
            f'REFERENCES {self.quote_identifier(related_schema)}.{self.quote_identifier(related_table)} '
            f'({related_columns_str})'
            f'{on_delete_str}{on_update_str}'
            f'{deferrable_str}{initially_deferred_str}'
        )

    def rename_index_sql(self, schema_name, table_name, old_name, new_name):
        q = self.quote_identifier
        return f'ALTER INDEX {q(schema_name)}.{q(old_name)} RENAME TO {q(new_name)};'

    def create_index_sql(self, schema_name, table_name, columns,
                         index_name=None, unique=False, method=None,
                         with_options=None, tablespace=None, where=None, opclasses=None):
        """Genera CREATE INDEX.

        Args:
            schema_name: Nome dello schema.
            table_name: Nome della tabella.
            columns: Dict {colonna: sort_order} o lista colonne.
            index_name: Nome dell'indice.
            unique: Se True, indice UNIQUE.
            method: Metodo (default: btree).
            with_options: Dict opzioni WITH.
            opclasses: Nomi delle classi di operatori per colonna.
            tablespace: Tablespace.
            where: Condizione WHERE.

        Returns:
            str: Comando CREATE INDEX.
        """
        with_options = with_options or {}
        method = method or "btree"

        q = self.quote_identifier
        if not isinstance(columns, dict):
            columns = dict.fromkeys(columns)
        opclasses = {} if opclasses is None else opclasses
        validate_opclasses(columns, opclasses)
        column_defs = []
        for column, order in columns.items():
            parts = [q(column)]
            if column in opclasses:
                parts.append(".".join(q(part) for part in opclasses[column].split(".")))
            if order:
                parts.append(order)
            column_defs.append(" ".join(parts))
        column_list = ", ".join(column_defs)

        with_parts = [f"{key} = {value}" for key, value in with_options.items()]
        with_clause = f"WITH ({', '.join(with_parts)})" if with_parts else ""
        tablespace_clause = f"TABLESPACE {q(tablespace)}" if tablespace else ""
        where_clause = f"WHERE {where}" if where else ""
        full_table_name = f'{q(schema_name)}.{q(table_name)}'
        unique_clause = ' UNIQUE ' if unique else " "

        clauses = [
            f"CREATE{unique_clause}INDEX {q(index_name)} ON {full_table_name}",
            f"USING {method} ({column_list})", with_clause, tablespace_clause, where_clause,
        ]
        return ' '.join(clause for clause in clauses if clause) + ';'

    def drop_table_pkey_sql(self, schema_name, table_name):
        """Genera DROP della PRIMARY KEY.

        Args:
            schema_name: Nome dello schema.
            table_name: Nome della tabella.

        Returns:
            str: Comando SQL.
        """
        full_table = self.table_fullname(schema_name, table_name)
        constraint = self.quote_identifier(table_name + '_pkey')
        return f'ALTER TABLE {full_table} DROP CONSTRAINT IF EXISTS {constraint};'

    def add_table_pkey_sql(self, schema_name, table_name, pkeys):
        """Genera ADD PRIMARY KEY.

        Args:
            schema_name: Nome dello schema.
            table_name: Nome della tabella.
            pkeys: Stringa colonne separate da virgola.

        Returns:
            str: Comando SQL.
        """
        full_table = self.table_fullname(schema_name, table_name)
        columns = ','.join(self.quote_identifier(col) for col in pkeys.split(','))
        return f'ALTER TABLE {full_table} ADD PRIMARY KEY ({columns});'

    def count_check_sql(self, check, expected, message):
        """Return a statement that aborts the transaction when ``check`` is not ``expected``."""
        literal = message.replace("'", "''")
        return (f"DO $asq$ BEGIN IF ({check}) <> {expected} THEN RAISE EXCEPTION '{literal}'; "
                f"END IF; END $asq$")

    def comment_on_column_sql(self, schema_name, table_name, column_name,
                              comment):
        """Genera COMMENT ON COLUMN (idempotente; None rimuove il commento).

        Args:
            schema_name: Nome dello schema.
            table_name: Nome della tabella.
            column_name: Nome della colonna.
            comment: Testo del commento, o None per rimuoverlo.

        Returns:
            str: Comando SQL senza punto e virgola finale.
        """
        value = self._comment_literal(comment)
        return (
            f'COMMENT ON COLUMN {self.quote_identifier(schema_name)}.{self.quote_identifier(table_name)}.{self.quote_identifier(column_name)} '
            f'IS {value}'
        )

    def comment_on_table_sql(self, schema_name, table_name, comment):
        """Genera COMMENT ON TABLE (idempotente; None rimuove il commento).

        Args:
            schema_name: Nome dello schema.
            table_name: Nome della tabella.
            comment: Testo del commento, o None per rimuoverlo.

        Returns:
            str: Comando SQL senza punto e virgola finale.
        """
        value = self._comment_literal(comment)
        return f'COMMENT ON TABLE {self.quote_identifier(schema_name)}.{self.quote_identifier(table_name)} IS {value}'

    def _comment_literal(self, comment):
        """Quota il testo di un commento come literal SQL (NULL se None)."""
        if comment is None:
            return 'NULL'
        escaped = comment.replace("'", "''")
        return f"'{escaped}'"

    def create_extension_sql(self, extension_name):
        """Genera CREATE EXTENSION IF NOT EXISTS.

        Args:
            extension_name: Nome dell'estensione.

        Returns:
            str: Comando SQL.
        """
        return f"CREATE EXTENSION IF NOT EXISTS {self.quote_identifier(extension_name)};"

    def execute(self, sql, auto_commit=False, manager=False):
        """Esegue un comando SQL sul database PostgreSQL.

        Args:
            sql: Comando SQL da eseguire.
            auto_commit: Se True, commit automatico.
            manager: Se True, usa connessione di sistema.
        """
        import psycopg
        if isinstance(self.connection_params, str):
            conn = psycopg.connect(self.connection_params, autocommit=auto_commit)
        else:
            conn = psycopg.connect(**self.connection_params, autocommit=auto_commit)
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
            if not auto_commit:
                conn.commit()
        finally:
            conn.close()
