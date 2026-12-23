"""PostgreSQL key equality must survive grouping and joins."""


def _tables(structure):
    for schema, item in structure.get('root', {}).get('schemas', {}).items():
        for name, table in item.get('tables', {}).items():
            yield schema, name, table


def key_columns(structure):
    """Include both ends, even when only one table declares the FK."""
    keys = set()
    for schema, name, table in _tables(structure):
        attrs = table.get('attributes', {})
        for column in (attrs.get('pkeys') or '').split(','):
            if column.strip():
                keys.add((schema, name, column.strip()))
        for column in attrs.get('relation_keys', ()):
            keys.add((schema, name, column))
        for relation in table.get('relations', {}).values():
            edge = relation['attributes']
            for column in edge['columns']:
                keys.add((schema, name, column))
            for column in edge['related_columns']:
                keys.add((edge['related_schema'], edge['related_table'], column))
    return keys


def key_errors(structure, keys):
    for schema, name, table in _tables(structure):
        for column in table.get('attributes', {}).get('relation_keys', ()):
            if column not in table['columns']:
                yield f'{schema}.{name}.{column}: unknown relation key'
        for column, item in table['columns'].items():
            if (schema, name, column) not in keys:
                continue
            attrs = item['attributes']
            for k in ('sql_type', 'dtype'):
                if str(attrs.get(k)).split('.')[-1].strip(' "').lower() == 'citext':
                    yield (f'{schema}.{name}.{column}: citext is forbidden in primary keys '
                           'and relation keys, including virtual relations')
                    break


def check_key_types(desired, actual):
    """Check physical types before diffing. Consume hints on working copies only."""
    from .exceptions import SqlMigrationError
    keys = key_columns(desired) | key_columns(actual)
    for structure in (desired, actual):
        for error in key_errors(structure, keys):
            raise SqlMigrationError(error)
    for _, _, table in _tables(desired):
        table['attributes'].pop('relation_keys', None)
    for _, _, table in _tables(actual):
        for item in table['columns'].values():
            if item['attributes'].get('sql_type') == 'citext':
                del item['attributes']['sql_type']
