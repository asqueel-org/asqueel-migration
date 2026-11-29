"""Unit checks for external MySQL/SQL Server types and size widening (no database)."""

import pytest

from asqueel_migration.command_builder import CommandBuilderMixin
from asqueel_migration.readers.mssql_reader import MssqlReader
from asqueel_migration.readers.mysql_reader import MYSQL_TYPES_DICT


@pytest.mark.parametrize(('old', 'new', 'widens'), [
    ('0:50', '0:80', True),
    ('0:50', '0:10', False),
    ('50', '50', True),
    ('10,2', '12,2', True),
    ('10,2', '12,3', True),
    ('10,2', '10,0', False),
    ('10,2', '10,3', False),
    ('0:50', None, True),
    (None, '0:50', False),
    ('10,2', '0:50', False),
])
def test_size_widens(old, new, widens):
    assert CommandBuilderMixin._size_widens(old, new) is widens


@pytest.mark.parametrize(('data_type', 'max_length', 'precision', 'scale', 'dtype', 'size'), [
    ('varchar', 50, None, None, 'A', '0:50'),
    ('varchar', -1, None, None, 'T', None),
    ('char', 3, None, None, 'C', '3'),
    ('smallint', None, None, None, 'I', None),
    ('tinyint', None, None, None, 'I', None),
    ('real', None, None, None, 'R', None),
    ('datetime', None, None, None, 'DH', None),
    ('smalldatetime', None, None, None, 'DH', None),
    ('binary', 16, None, None, 'O', None),
    ('image', None, None, None, 'O', None),
])
def test_mssql_external_types(data_type, max_length, precision, scale, dtype, size):
    col = {'_mssql_data_type': data_type, '_mssql_max_length': max_length,
           '_mssql_numeric_precision': precision, '_mssql_numeric_scale': scale,
           '_mssql_is_identity': 0}
    assert MssqlReader()._map_dtype(col) == dtype
    assert col.get('size') == size


@pytest.mark.parametrize(('data_type', 'dtype'), [
    ('smallint', 'I'), ('mediumint', 'I'), ('tinytext', 'T'), ('binary', 'O'),
    ('varbinary', 'O'), ('tinyblob', 'O'), ('mediumblob', 'O'),
])
def test_mysql_external_types(data_type, dtype):
    assert MYSQL_TYPES_DICT[data_type] == dtype
