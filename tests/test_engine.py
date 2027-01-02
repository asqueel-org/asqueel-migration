"""Selection of the migration engine: database_for(..., engine=...)."""
import json
import sqlite3
import sys
import types
from importlib.metadata import requires

import pytest
from packaging.requirements import Requirement

from asqueel_migration import (
    JsonStructureProducer,
    RustDatabase,
    SqliteDatabase,
    database_for,
    migrate,
    migration_plan,
)
from asqueel_migration.engine import CONTRACT, RUST_ENGINE_SERIES, PgSession, SqliteSession
from asqueel_migration.exceptions import SqlMigrationError, SqlValidationError
from asqueel_migration.service import StaleMigrationPlan


def structure():
    return JsonStructureProducer({"db": "example", "schemas": [{"name": "main", "tables": [
        {"name": "items", "pkey": "id", "columns": [{"name": "id", "dtype": "L"}, {"name": "label", "dtype": "T"}]},
    ]}]}).get_json_struct()


@pytest.fixture
def engine_module(monkeypatch):
    """Replace the Rust engine package with a stand-in."""
    def install(module):
        monkeypatch.setitem(sys.modules, "asqueel_migration_engine", module)
    return install


def test_rust_extra_matches_the_supported_engine_series():
    dependencies = [Requirement(item) for item in requires("asqueel-migration") or []]
    engine, = [dep for dep in dependencies if dep.name == "asqueel-migration-engine"]
    assert engine.marker and engine.marker.evaluate({"extra": "rust"})
    for extra in ("", "all"):
        assert not engine.marker.evaluate({"extra": extra})
        assert not any(dep.name == "asqueel-migration" and "rust" in dep.extras
                       and (not dep.marker or dep.marker.evaluate({"extra": extra}))
                       for dep in dependencies)
    assert "0.5.0" not in engine.specifier
    assert "0.5.1" not in engine.specifier
    assert "0.5.2" not in engine.specifier
    assert f"{RUST_ENGINE_SERIES}.3" in engine.specifier
    assert f"{RUST_ENGINE_SERIES}.99" in engine.specifier
    assert "0.4.9" not in engine.specifier
    assert "0.6.0" not in engine.specifier


def test_python_is_the_default(tmp_path):
    assert isinstance(database_for("sqlite", {"dbname": str(tmp_path / "x.db")}), SqliteDatabase)


def test_unknown_engine_is_refused(tmp_path):
    with pytest.raises(SqlMigrationError, match=r"^Unknown migration engine 'go': use 'python' or 'rust'$"):
        database_for("sqlite", {"dbname": str(tmp_path / "x.db")}, engine="go")


def test_missing_engine_explains_the_required_wheel(tmp_path, engine_module):
    engine_module(None)
    with pytest.raises(SqlMigrationError) as raised:
        database_for("sqlite", {"dbname": str(tmp_path / "x.db")}, engine="rust")
    assert str(raised.value) == (f"engine='rust' needs the package asqueel-migration-engine >={RUST_ENGINE_SERIES}.3,<0.6; "
                                 "run python -m pip install 'asqueel-migration[rust]'")


@pytest.mark.parametrize("version, contract", [("0.5.0", CONTRACT), ("0.5.1", CONTRACT), ("0.5.2", CONTRACT),
                                               ("0.4.9", CONTRACT), ("0.6.0", CONTRACT),
                                               (f"{RUST_ENGINE_SERIES}.3", "asqueel-migration/2")])
def test_incompatible_engine_is_refused(tmp_path, engine_module, version, contract):
    engine_module(types.SimpleNamespace(__version__=version, CONTRACT=contract, run=None))
    with pytest.raises(SqlMigrationError) as raised:
        database_for("sqlite", {"dbname": str(tmp_path / "x.db")}, engine="rust")
    assert str(raised.value) == (f"asqueel-migration-engine {version} (contract {contract}) does not match: "
                                 f"asqueel-migration needs >={RUST_ENGINE_SERIES}.3,<0.6 with contract {CONTRACT}")


def test_caller_connection_only_for_sqlite_and_postgres(engine_module):
    engine_module(types.SimpleNamespace(__version__=f"{RUST_ENGINE_SERIES}.3", CONTRACT=CONTRACT, run=None))
    with pytest.raises(SqlMigrationError, match="^Only SQLite and PostgreSQL migrate through a caller connection"):
        database_for("duckdb", {"dbname": "x.duckdb"}, engine="rust", connection=object())


def test_deprecated_services_are_refused_on_the_rust_engine(engine_module, tmp_path):
    from asqueel_migration import apply_migration, plan_migration

    engine_module(types.SimpleNamespace(__version__=f"{RUST_ENGINE_SERIES}.3", CONTRACT=CONTRACT, run=None))
    db = database_for("sqlite", {"dbname": str(tmp_path / "x.db")}, engine="rust")
    with pytest.raises(SqlMigrationError, match="plan_migration is not available with engine='rust'"):
        plan_migration(db, structure())
    with pytest.raises(SqlMigrationError, match="apply_migration is not available with engine='rust'"):
        apply_migration(db, structure(), expected_plan="x")


def test_rust_binding_preserves_explicit_sqlite_unique_index(tmp_path):
    pytest.importorskip("asqueel_migration_engine")
    desired = JsonStructureProducer({"db": "example", "schemas": [{"name": "main", "tables": [
        {"name": "items", "pkey": "id", "columns": [{"name": "id", "dtype": "I"}, {"name": "units", "dtype": "I"}],
         "indexes": [{"name": "uq_units", "columns": ["units"], "unique": True}]}
    ]}]}).get_json_struct()
    params = {"dbname": str(tmp_path / "inventory.db")}
    for owner in ("rust", "python"):
        db = database_for("sqlite", params, application_schemas=["main"], engine=owner)
        try:
            if owner == "rust":
                assert migrate(db, desired)["verified"]
            plan = migration_plan(db, desired, allow_removals=True)
            assert plan["empty"] and not plan["skipped"] and not plan["sql"].strip()
        finally:
            db.closeConnection()


def test_rust_engine_plans_and_migrates_like_python(tmp_path):
    pytest.importorskip("asqueel_migration_engine")
    results = {}
    for engine in ("python", "rust"):
        # The plan identifier includes the database name: both engines start from the same empty file.
        path = tmp_path / "example.db"
        path.unlink(missing_ok=True)
        sqlite3.connect(path).close()
        db = database_for("sqlite", {"dbname": str(path)}, application_schemas=["main"], engine=engine)
        plan = migration_plan(db, structure(), analyze=True)
        result = migrate(db, structure(), expected_plan=plan)
        with pytest.raises(StaleMigrationPlan, match="The migration plan changed"):
            migrate(db, {**structure()}, expected_plan="0" * 64)
        with pytest.raises(SqlValidationError):
            migration_plan(db, {"root": {"entity": "db"}})
        db.closeConnection()
        results[engine] = (plan["sql"], result["remaining"], result["verified"])
    assert results["python"] == results["rust"]
    assert isinstance(database_for("sqlite", {"dbname": "x"}, engine="rust"), RustDatabase)


@pytest.mark.parametrize("driver_error, module, kind, text, args", [
    ({"driver": "psycopg", "class": "", "message": "operator does not exist", "sqlstate": "42883"},
     "psycopg", "UndefinedFunction", "operator does not exist", ("operator does not exist",)),
    ({"driver": "sqlite3", "class": "IntegrityError", "message": "UNIQUE constraint failed: t.a", "code": 2067},
     "sqlite3", "IntegrityError", "UNIQUE constraint failed: t.a", ("UNIQUE constraint failed: t.a",)),
    ({"driver": "pymysql", "class": "IntegrityError", "message": "(1062, \"Duplicate entry '1'\")", "code": 1062,
      "sqlstate": "23000", "diag": {"message": "Duplicate entry '1'"}},
     "pymysql", "IntegrityError", "(1062, \"Duplicate entry '1'\")", (1062, "Duplicate entry '1'")),
    ({"driver": "pymssql", "class": "IntegrityError", "message": "(2627, b'x')", "code": 2627,
      "diag": {"text": "x"}},
     "pymssql", "IntegrityError", "(2627, b'x')", (2627, b"x")),
    ({"driver": "duckdb", "class": "ConstraintException", "message": "Constraint Error: duplicate"},
     "duckdb", "ConstraintException", "Constraint Error: duplicate", ("Constraint Error: duplicate",)),
])
def test_driver_errors_become_the_exceptions_of_the_python_drivers(driver_error, module, kind, text, args):
    from asqueel_migration.engine import _driver_exception

    package = pytest.importorskip(module)
    classes = {"psycopg": "errors", "pymysql": "err", "pymssql": "exceptions"}
    error = _driver_exception(driver_error)
    expected = getattr(getattr(package, classes[module]) if module in classes else package, kind)
    assert (type(error), str(error), error.args) == (expected, text, args)
    if module == "sqlite3":
        assert error.sqlite_errorcode == 2067
    if module == "pymysql":
        assert error.sqlstate == "23000"


def test_sqlite_session_preserves_caller_row_factory():
    connection = sqlite3.connect(":memory:")
    try:
        connection.row_factory = lambda cursor, row: {"value": row[0]}
        session = SqliteSession(connection)
        assert json.loads(session.query("SELECT ? AS value", "[42]")) == [[42]]
        assert connection.execute("SELECT 42 AS value").fetchone() == {"value": 42}
    finally:
        connection.close()


@pytest.mark.postgresql
def test_pg_session_preserves_caller_row_factory(pg_server):
    import psycopg

    with psycopg.connect(**pg_server, dbname="postgres", row_factory=psycopg.rows.dict_row) as connection:
        session = PgSession(connection)
        assert json.loads(session.query("SELECT $1::integer AS value", "[42]")) == [[42]]
        assert connection.execute("SELECT 42 AS value").fetchone() == {"value": 42}


def test_engine_service_contract_and_reviewed_plan(engine_module):
    calls = []

    def run(payload, session):
        assert session is None
        job = json.loads(payload)
        request = job.pop("request")
        assert job == {"backend": "sqlite", "connection": {"dbname": "example.db"},
                       "application_schemas": ["main"], "tenant_schemas": ["tenant"], "read_only_schemas": ["shared"]}
        assert request["contract"] == CONTRACT
        calls.append(request)
        return json.dumps({"ok": True, "result": {"catalog": {"tables": []}, "plan_id": "reviewed"}})

    engine_module(types.SimpleNamespace(__version__="0.5.3", CONTRACT=CONTRACT, run=run))
    with pytest.raises(SqlMigrationError, match="dbname"):
        database_for("sqlite", {}, engine="rust")
    db = database_for("sqlite", {"dbname": "example.db"}, engine="rust", application_schemas=["main"],
                      tenant_schemas=["tenant"], read_only_schemas=["shared"])
    db.connection_params().clear()
    assert db.get_dbname() == "example.db"
    assert db.catalog() == {"tables": []}
    target = structure()
    plan = migration_plan(db, target, analyze=True, backup=True)
    migrate(db, target, expected_plan=plan, backup=True)
    assert [r["op"] for r in calls] == ["catalog", "migration_plan", "migrate"]
    assert "structure" not in calls[0]
    assert calls[1]["structure"] == calls[2]["structure"] == target
    assert calls[1]["options"]["analyze"] is True
    assert calls[1]["options"]["backup"] is calls[2]["options"]["backup"] is True
    assert "expected_plan" not in calls[1]
    assert calls[2]["expected_plan"] == plan


def test_caller_driver_error_and_transaction_are_preserved(engine_module):
    from asqueel_migration.exceptions import MigrationExecutionError

    failures = []

    def run(payload, session):
        assert session.error is None
        assert session.in_transaction()
        with pytest.raises(sqlite3.IntegrityError) as raised:
            session.batch("INSERT INTO t VALUES (1)")
        failures.append(raised.value)
        assert session.error is raised.value
        error = {
            "type": "MigrationExecutionError", "phase": "apply", "rolled_back": True,
            "partial_state_possible": False, "message": "failed",
            "driver_error": {"message": str(raised.value)},
        }
        return json.dumps({"ok": False, "error": error})

    engine_module(types.SimpleNamespace(__version__="0.5.3", CONTRACT=CONTRACT, run=run))
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE TABLE t(id INTEGER PRIMARY KEY)")
        conn.execute("BEGIN")
        conn.execute("INSERT INTO t VALUES (1)")
        db = database_for("sqlite", {"dbname": ":memory:"}, connection=conn, engine="rust")
        for _ in range(2):
            with pytest.raises(MigrationExecutionError) as raised:
                migrate(db, structure())
            assert raised.value.original_error is failures[-1]
            assert raised.value.rolled_back and not raised.value.partial_state_possible
        assert failures[0] is not failures[1]
        db.closeConnection()
        assert conn.in_transaction
        conn.rollback()
        assert conn.execute("SELECT COUNT(*) FROM t").fetchone() == (0,)
    finally:
        conn.close()


def test_service_errors_and_encoded_session_values():
    from asqueel_migration.engine import _encode, _raise
    from asqueel_migration.exceptions import SqlConnectionException

    assert _encode((memoryview(b"ab"), [None, 42, "è"])) == [[97, 98], [None, 42, "è"]]
    with pytest.raises(SqlValidationError) as invalid:
        _raise({"type": "SqlValidationError", "message": "invalid", "errors": ["missing table", "bad type"]})
    assert invalid.value.errors == ["missing table", "bad type"]
    with pytest.raises(SqlConnectionException) as unavailable:
        _raise({"type": "SqlConnectionException", "message": "failed", "dbname": "example", "original_error": "offline"})
    assert unavailable.value.dbname == "example"
    with pytest.raises(StaleMigrationPlan, match="changed"):
        _raise({"type": "StaleMigrationPlan", "message": "changed"})
    with pytest.raises(SqlMigrationError, match="NewError: detail"):
        _raise({"type": "NewError", "message": "detail"})
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        _raise({"type": "DriverError", "message": "locked",
                "driver_error": {"driver": "sqlite3", "class": "OperationalError", "message": "locked"}})
