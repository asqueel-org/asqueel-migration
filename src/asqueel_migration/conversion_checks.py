"""Collect conversion predicates without touching table data, then evaluate by table."""

from .exceptions import SqlMigrationError


class ConversionChecks:
    """One migration only. SQL predicates always come from the dialect, never a supplied plan."""

    def __init__(self):
        self.tables = {}
        self.counts = None
        self.rows = {}

    def add(self, schema, table, column, predicate, before, after):
        """Return provisional zeroes during discovery, measured values during rendering."""
        key = (schema, table)
        spec = (predicate, before, after)
        if self.counts is None:
            self.tables.setdefault(key, {})[column] = spec
            return 0, 0
        if self.tables.get(key, {}).get(column) != spec:
            raise SqlMigrationError('Conversion changed during migration preparation')
        return self.counts[key][column]

    def measure(self, execute, quote):
        """COUNT returns zeroes on an empty table without evaluating any casts."""
        self.counts = {}
        for key, columns in sorted(self.tables.items()):
            fields = ['count(*)']
            for name, (predicate, _, _) in columns.items():
                fields.extend((f'count(CASE WHEN {predicate} THEN 1 END)', f'count({quote(name)})'))
            target = '.'.join(map(quote, key))
            row = execute(f"SELECT {', '.join(fields)} FROM {target}").fetchone()
            self.counts[key] = {
                name: (row[2 * i + 1], row[0] - row[2 * i + 2]) for i, name in enumerate(columns)
            }
            self.rows[key] = row[0]

    def report(self):
        result = {}
        for key, columns in self.tables.items():
            entry = {'columns': {}}
            if self.counts is not None:
                entry['rows'] = self.rows[key]
            for name, (_, before, after) in columns.items():
                change = {'from': before, 'to': after}
                if self.counts is not None:
                    change['incompatible'], change['nulls'] = self.counts[key][name]
                entry['columns'][name] = change
            result['.'.join(key)] = entry
        return result
