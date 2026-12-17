"""
structures.py - Data structures and utilities for the SQL migration system
==========================================================================

This module defines the **core data structures** used by the entire
migration system. It provides:

1. **Constants** describing the database object hierarchy (ENTITY_TREE)
   and column metadata keys (COL_JSON_KEYS).

2. **Factory functions** (new_*_item) that create normalized JSON
   dictionaries for each type of database entity: schema, table, column,
   index, relation (foreign key), constraint, extension, event trigger.
   These factories ensure a uniform structure used by both the ORM
   extractor and the DB extractor.

3. **Utility functions** shared across modules: hashing for unique names,
   camelCase-to-snake_case conversion, attribute cleanup.

The normalized JSON format has this hierarchical structure::

    root
    └── schemas
        └── <schema_name>
            └── tables
                └── <table_name>
                    ├── columns
                    ├── relations (foreign keys)
                    ├── constraints (UNIQUE, CHECK, etc.)
                    └── indexes

Each entity is a dictionary containing at least:
- ``entity``: the entity type ("schema", "table", "column", etc.)
- ``entity_name``: the identifying name of the entity
- ``attributes``: dictionary of type-specific attributes
"""

import hashlib
import json
import re
from collections import defaultdict

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

FORMAT_VERSION = '1.0'
"""Version of the normalized JSON contract.

Producers may declare it as an optional top-level ``format_version``
key next to ``root``; the package validates and strips it at the
boundary (the migrator diffs the ``root`` subtree only).
"""

DTYPE_CODES = (
    'A', 'B', 'C', 'D', 'DH', 'DHZ', 'DT', 'H', 'HZ', 'I', 'L', 'M',
    'N', 'O', 'P', 'R', 'T', 'TSV', 'VEC', 'X', 'Z', 'jsonb', 'serial', 'serial4',
)
"""Closed set of normalized dtype codes accepted by the contract."""

ENTITY_TREE = {
    'schemas': {
        'functions': None,
        'tables': {
            'triggers': None,
            'columns': None,
            'relations': None,
            'constraints': None,
            'indexes': None,
        }
    }
}
"""Tree describing the hierarchy of database objects.

Used to recursively navigate the JSON structure.
``None`` indicates a leaf node (no children).
"""

COL_JSON_KEYS = (
    "dtype", "sql_type", "notnull", "sqldefault", "size",
    "unique", "extra_sql", "generated_expression", "comment"
)
"""Column attribute keys preserved in the JSON structure.

Both producers and database readers filter column attributes
keeping only these keys, ensuring a homogeneous comparison.
"""


# ---------------------------------------------------------------------------
# Factory functions for creating normalized JSON entities
# ---------------------------------------------------------------------------

def new_structure_root(dbname):
    """Create the root structure of the migration JSON.

    This is the top-level container that holds all schemas,
    extensions, and event triggers for the database.

    Args:
        dbname: Name of the database.

    Returns:
        dict: Root structure with keys ``root.schemas``, ``root.extensions``,
        ``root.event_triggers``.
    """
    return {
        'root': {
            'entity': 'db',
            'entity_name': dbname,
            'schemas': {},
            'extensions': {},
            'event_triggers': {}
        }
    }


def new_schema_item(schema_name):
    """Create a JSON item for a database schema.

    The schema groups tables under their physical namespace.

    Args:
        schema_name: Physical schema name.

    Returns:
        dict: Schema item with empty ``tables``.
    """
    return {
        'entity': 'schema',
        'entity_name': schema_name,
        'tables': {},
        'schema_name': schema_name,
    }


def new_function_item(schema_name, function_name, attributes=None):
    """Build a PostgreSQL function keyed by its input type signature."""
    attrs = {'language': 'plpgsql', 'arguments': '', 'volatility': 'VOLATILE',
             'security': 'INVOKER', **(attributes or {})}
    for key in ('volatility', 'security'):
        attrs[key] = attrs[key].upper()
    identity = attrs.get('identity_arguments', attrs['arguments'])
    if identity == attrs['arguments']:
        attrs.pop('identity_arguments', None)
    return {'entity': 'function', 'entity_name': f'{function_name}({identity})',
            'schema_name': schema_name, 'attributes': attrs}


def new_trigger_item(schema_name, table_name, trigger_name, attributes=None, *, on_change_sql=None):
    """Build a named PostgreSQL table trigger. Optional SQL runs after installation."""
    attrs = {'timing': 'AFTER', 'for_each': 'ROW', 'function_schema': schema_name,
             'arguments': [], 'enabled': 'O', **(attributes or {})}
    for key in ('timing', 'for_each'):
        attrs[key] = attrs[key].upper()
    attrs['events'] = sorted(e.upper() for e in attrs.get('events', []))
    item = {'entity': 'trigger', 'entity_name': trigger_name, 'schema_name': schema_name,
            'table_name': table_name, 'attributes': attrs}
    if on_change_sql:
        item['on_change_sql'] = on_change_sql
    return item


def new_extension_item(extension_name):
    """Create a JSON item for a PostgreSQL extension.

    Extensions (e.g. ``uuid-ossp``, ``pg_trgm``) are detected
    automatically from ORM column attributes or extracted from the DB.

    Args:
        extension_name: Name of the PostgreSQL extension.

    Returns:
        dict: Extension item with empty ``attributes``.
    """
    return {
        'entity': 'extension',
        'entity_name': extension_name,
        'attributes': {},
    }


def new_event_trigger_item(event_trigger_name):
    """Create a JSON item for a PostgreSQL event trigger.

    Event triggers are database-level triggers (not table-level)
    that respond to DDL events such as CREATE, ALTER, DROP.

    Args:
        event_trigger_name: Name of the event trigger.

    Returns:
        dict: Event trigger item with empty ``attributes``.
    """
    return {
        'entity': 'event_trigger',
        'entity_name': event_trigger_name,
        'attributes': {},
    }


def new_table_item(schema_name, table_name):
    """Create a JSON item for a database table.

    The item includes empty containers for columns, relations, constraints
    and indexes that will be populated later by the extractors.

    Args:
        schema_name: Name of the containing schema.
        table_name: Name of the table.

    Returns:
        dict: Table item with empty ``columns``, ``relations``, ``constraints``,
        ``indexes`` and ``pkeys`` set to None in attributes.
    """
    return {
        'entity': 'table',
        'entity_name': table_name,
        "attributes": {"pkeys": None},
        "columns": {},
        "relations": {},
        "constraints": {},
        "indexes": {},
        'schema_name': schema_name,
        'table_name': table_name
    }


def new_column_item(schema_name, table_name, column_name, attributes=None):
    """Create a JSON item for a database column.

    Attributes are cleaned via :func:`clean_attributes` to remove
    empty or default values.

    Args:
        schema_name: Name of the schema.
        table_name: Name of the table.
        column_name: Name of the column.
        attributes: Dictionary of attributes (dtype, size, notnull, etc.).

    Returns:
        dict: Column item with cleaned attributes.
    """
    if attributes and attributes.get('dtype') == 'VEC' and 'size' in attributes:
        attributes = {**attributes, 'size': vector_dimension(attributes['size'])}
    return {
        "entity": "column",
        "entity_name": column_name,
        "attributes": clean_attributes(attributes),
        "schema_name": schema_name,
        "table_name": table_name,
        "column_name": column_name
    }


def new_constraint_item(schema_name, table_name, columns, constraint_type,
                        constraint_name=None, check_clause=None):
    """Create a JSON item for a constraint (multi-column UNIQUE or CHECK).

    UNIQUE constraints get a structural hashed name computed from the
    columns. CHECK constraints are clause-based: hashing on columns is
    meaningless, so they are keyed by their user-given name, which is
    therefore required.

    Args:
        schema_name: Name of the schema.
        table_name: Name of the table.
        columns: List of columns involved in the constraint (UNIQUE).
        constraint_type: Type of constraint ("UNIQUE" or "CHECK").
        constraint_name: Explicit constraint name (required for CHECK).
        check_clause: Constraint clause (CHECK only). Producers must
            write it as PostgreSQL prints it (e.g. ``(rating >= 0)``)
            to avoid spurious diffs against the introspected form.

    Returns:
        dict: Constraint item keyed by hashed name (UNIQUE) or by the
        constraint name (CHECK).
    """
    if constraint_type == 'CHECK':
        if not constraint_name:
            raise ValueError('CHECK constraints require an explicit constraint_name')
        return {
            "entity": "constraint",
            "entity_name": constraint_name,
            "attributes": {
                "constraint_name": constraint_name,
                "constraint_type": "CHECK",
                "check_clause": check_clause,
            },
            "schema_name": schema_name,
            "table_name": table_name,
        }
    hashed_entity_name = hashed_name(
        schema=schema_name, table=table_name,
        columns=columns, obj_type='cst'
    )
    return {
        "entity": "constraint",
        "entity_name": hashed_entity_name,
        "attributes": {
            "columns": columns,
            "constraint_name": constraint_name or hashed_entity_name,
            "constraint_type": constraint_type
        },
        "schema_name": schema_name,
        "table_name": table_name,
    }


def new_relation_item(schema_name, table_name, columns, attributes=None,
                      constraint_name=None):
    """Create a JSON item for a relation (foreign key).

    Relations link columns of one table to columns of another table
    (related_schema.related_table.related_columns). The name is hashed
    for uniqueness.

    Args:
        schema_name: Name of the source table's schema.
        table_name: Name of the source table.
        columns: List of source columns of the FK.
        attributes: Dictionary with related_table, related_schema,
            related_columns, on_delete, on_update, deferrable, etc.
        constraint_name: Explicit FK constraint name (optional).

    Returns:
        dict: Relation item with cleaned attributes and hashed name.
    """
    attributes = dict(attributes or {})
    attributes['columns'] = columns
    hashed_entity_name = hashed_name(
        schema=schema_name, table=table_name,
        columns=columns, obj_type='fk'
    )
    constraint_name = constraint_name or hashed_entity_name
    attributes['constraint_name'] = constraint_name
    return {
        "entity": "relation",
        "entity_name": hashed_entity_name,
        "attributes": clean_attributes(attributes),
        "schema_name": schema_name,
        "table_name": table_name
    }


def validate_opclasses(columns, opclasses):
    """Accept literal PostgreSQL names, never SQL or prequoted paths."""
    if not isinstance(opclasses, dict):
        raise ValueError("opclasses must be a mapping")
    for key, name in opclasses.items():
        if key not in columns:
            raise ValueError(f"opclasses: {key!r} is not an index key")
        if not isinstance(name, str) or not re.fullmatch(
            r"[A-Za-z_][A-Za-z_0-9$]{0,62}(?:\.[A-Za-z_][A-Za-z_0-9$]{0,62})?", name
        ):
            raise ValueError(f"opclasses: invalid identifier {name!r} for {key!r}")


def new_index_item(schema_name, table_name, columns, attributes=None,
                   index_name=None):
    """Create a JSON item for a database index.

    Indexes can have additional attributes such as method (btree, gin, gist),
    WITH options, tablespace, WHERE condition and per-column sort order.

    Args:
        schema_name: Name of the schema.
        table_name: Name of the table.
        columns: List of indexed columns.
        attributes: Dictionary with method, opclasses, with_options, tablespace,
            unique, where, columns (dict column->sorting).
        index_name: Explicit index name (optional).

    Returns:
        dict: Index item with cleaned attributes and hashed name.
    """
    attributes = dict(attributes or {})
    hashed_entity_name = hashed_name(
        schema=schema_name, table=table_name,
        columns=columns, obj_type='idx'
    )
    if 'opclasses' in attributes:
        validate_opclasses(columns, attributes['opclasses'])
    attributes['index_name'] = index_name or hashed_entity_name
    return {
        "entity": "index",
        "entity_name": hashed_entity_name,
        "attributes": clean_attributes(attributes),
        "schema_name": schema_name,
        "table_name": table_name
    }


# ---------------------------------------------------------------------------
# Utility functions
# ---------------------------------------------------------------------------

def nested_defaultdict():
    """Create a recursively nested defaultdict.

    Used to build tree structures where any intermediate level is
    created automatically on access. For example::

        d = nested_defaultdict()
        d['db']['schemas']['myschema']['tables']['mytable'] = {...}

    Returns:
        defaultdict: A defaultdict that creates other defaultdicts as default.
    """
    return defaultdict(nested_defaultdict)


def camel_to_snake(camel_str):
    """Convert a camelCase string to snake_case.

    Used to normalize ORM relation (joiner) attributes, which arrive
    in camelCase (e.g. ``onDeleteSql`` -> ``on_delete_sql``).

    Args:
        camel_str: String in camelCase format.

    Returns:
        str: String converted to snake_case.
    """
    snake_str = re.sub(r'(?<!^)([A-Z])', r'_\1', camel_str)
    return snake_str.lower()


def json_equal(json1, json2):
    """Compare two JSON structures regardless of element order.

    Serializes both structures with sorted keys and compares the resulting
    strings. Useful for verifying that two structures are semantically
    equivalent even if dictionaries have different ordering.

    Args:
        json1: First JSON structure (dict/list).
        json2: Second JSON structure (dict/list).

    Returns:
        bool: True if the structures are equivalent.
    """
    json1_str = json.dumps(json1, sort_keys=True)
    json2_str = json.dumps(json2, sort_keys=True)
    return json1_str == json2_str


def unique_index_column(attributes, pkeys):
    """Legacy single-column UNIQUE indexes represent column uniqueness.

    Partial, expression and multi-column indexes retain their own semantics.
    """
    columns = list(attributes.get('columns', {}))
    if (attributes.get('unique') and len(columns) == 1
            and not attributes.get('where') and not attributes.get('expressions')
            and columns[0] != pkeys):
        return columns[0]
    return None


def clean_attributes(attributes):
    """Remove attributes with empty, None, False or default values.

    This function normalizes attribute dictionaries by removing keys
    whose value is considered "empty" or irrelevant for comparison:
    None, empty dict, False, empty list, empty string, "NO ACTION"
    (which is the default for on_delete/on_update in FK).

    Args:
        attributes: Dictionary of attributes to clean.

    Returns:
        dict: Dictionary with only significant attributes.
    """
    return {
        k: v for k, v in attributes.items()
        if v not in (None, {}, False, [], '', "NO ACTION")
    }


def hashed_name(schema, table, columns, obj_type='idx'):
    """Generate a unique and deterministic name for constraints or indexes.

    Combines schema, table, columns and type into an identifying string,
    computes its MD5 hash and uses the first 8 characters as suffix.
    This ensures short, unique and time-stable names.

    The resulting format is ``{obj_type}_{hash8}``, for example:
    - ``idx_a3f2c1b0`` for an index
    - ``fk_7e4d9a12`` for a foreign key
    - ``cst_b5c8e3f1`` for a constraint

    Args:
        schema: Name of the schema.
        table: Name of the table.
        columns: List of columns involved.
        obj_type: Object type ('idx' for index, 'fk' for foreign key,
            'cst' for generic constraint).

    Returns:
        str: Unique name in the format ``{type}_{hash8}``.
    """
    columns_str = "_".join(columns)
    identifier = f"{schema}_{table}_{columns_str}_{obj_type}"
    hash_suffix = hashlib.md5(identifier.encode()).hexdigest()[:8]
    return f"{obj_type}_{hash_suffix}"


def vector_dimension(size):
    """Canonical pgvector dimension, or None for an unconstrained vector."""
    if size is None:
        return None
    if isinstance(size, (int, str)) and re.fullmatch(r'[0-9]{1,5}', str(size)):
        dimension = int(size)
        if 1 <= dimension <= 16000:
            return str(dimension)
    raise ValueError(f'VEC size must be an integer from 1 to 16000, got {size!r}')


def normalize_column_size(dtype, size):
    """Canonicalize varchar min:max sizes; databases retain only the maximum.

    Legacy ``:80`` and ``5:80`` both describe varchar(80), inspected as
    ``0:80``. Other dtype/size forms keep their existing semantics.
    """
    if dtype == 'A' and isinstance(size, str) and ':' in size:
        return f"0:{size.split(':', 1)[1]}"
    return size
