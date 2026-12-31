"""A MySQL unique constraint has an index with the same physical identity."""
from asqueel_migration.readers.mysql_reader import MysqlReader


def test_reconcile_only_explicit_same_ordered_key():
    key = ('app', 'test')
    names = ('explicit', 'constraint_only', 'reversed', 'ordinary')
    definitions = {name: {'attributes': {'index_name': name, 'unique': name != 'ordinary',
                                         'columns': {'a': None, 'b': None}}}
                   for name in names if name != 'constraint_only'}
    desired = {'root': {'schemas': {'app': {'tables': {'test': {'indexes': definitions}}}}}}
    unique = dict.fromkeys(names)
    indexes = {name: {'unique': True, 'constraint_type': 'UNIQUE',
                      'columns': {'a': 'DESC', 'b': None}} for name in names}
    indexes['reversed']['columns'] = {'b': None, 'a': None}
    MysqlReader()._match_unique_indexes(desired, {key: {'UNIQUE': unique}}, {key: indexes})
    assert sorted(unique) == ['constraint_only', 'ordinary', 'reversed']
    assert indexes['explicit']['constraint_type'] is None
    assert indexes['explicit']['columns']['a'] == 'DESC'
    assert all(indexes[n]['constraint_type'] == 'UNIQUE' for n in unique)
