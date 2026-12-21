"""Transport-independent migration operations on caller-owned databases.

The caller owns connection cleanup. No HTTP, MCP or Kajenn dependency belongs
here. Plan identifiers detect changes between review and execution; they are
not authorization tokens and cannot prevent concurrent external DDL.
"""

import copy
import hashlib
import json
import warnings
from contextlib import nullcontext

from .conversion_checks import ConversionChecks
from .exceptions import SqlMigrationError, SqlValidationError
from .migrator import SqlMigrator


class StaleMigrationPlan(SqlMigrationError):
    """The reviewed plan no longer matches the target and desired structure."""


class UnsupportedMigration(SqlMigrationError):
    """The target cannot perform all requested operations."""


def _prepare(database, structure, allow_removals=False, *, force=False, backup=False,
             ignore_constraint_name=True, collect=False):
    # The legacy constructor permits deferred assignment; service operations
    # require an explicit desired schema before inspecting the database.
    if structure is None:
        raise SqlValidationError(["structure must be a dict or a JSON document containing an object"])
    migrator = SqlMigrator(database, structure=structure, removeDisabled=not allow_removals,
                           force=force, backup=backup, ignore_constraint_name=ignore_constraint_name)
    if collect:
        migrator._conversion_checks = ConversionChecks()
    return migrator, _build_plan(migrator, force=force)


def _build_plan(migrator, *, force=False):
    # The plan records the caller's force flag, before backup implies force.
    database = migrator.db
    migrator.prepareMigrationCommands()
    sql = migrator.getChanges()
    warnings = list(migrator.warnings)
    skipped_changes = [dict(change) for change in migrator.skipped]
    skipped = [change["warning"] for change in skipped_changes]
    snapshot = {
        'database': database.get_dbname(),
        'target': {key: value for key, value in database.connection_params().items()
                   if key in {'host', 'port', 'user', 'dbname', 'database', 'server'}},
        'adapter': type(database.adapter).__name__,
        'current': migrator.sqlStructure,
        'desired': migrator.ormStructure,
        'sql': sql,
        'warnings': warnings,
        'allow_removals': not migrator.removeDisabled,
        'force': force,
        'backup': migrator.backup,
        'ignore_constraint_name': migrator.ignore_constraint_name,
    }
    plan_id = hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()
    # A changed generated expression emits no SQL, yet the database differs.
    empty = not sql.strip() and not any(
        change['capability'] == 'alter_generated_expression' for change in skipped_changes)
    return {
        'plan_id': plan_id, 'sql': sql, 'warnings': warnings,
        'skipped': skipped, 'skipped_changes': skipped_changes, 'empty': empty,
    }


def _structural_plan(migrator, plan):
    checks = migrator._conversion_checks
    if checks.tables:
        # Keep structural identifiers distinct from legacy execution fingerprints.
        plan['conversions'] = checks.report()
        plan['plan_id'] = hashlib.sha256(('structure:' + plan['plan_id']).encode()).hexdigest()
        plan['empty'] = False
    return plan


def _resolve(migrator, preview, force, connection=None):
    """Measure once per table, then generate the actual loss/backup handling."""
    db = migrator.db
    checks = migrator._conversion_checks
    catalog = migrator.sqlStructure
    if connection is not None:
        migrator._conversion_connection = connection
        migrator._conversion_reader = db.adapter.conversion_reader(connection)
        checks.measure(connection.execute, db.adapter.adaptSqlName)
    else:
        checks.measure(db.execute, db.adapter.adaptSqlName)
        if getattr(db, 'borrowed_connection', None) is None:
            db.commit()
    resolved = _build_plan(migrator, force=force)
    if migrator.sqlStructure != catalog:
        raise StaleMigrationPlan('The catalog changed during conversion planning')
    analysis = checks.report()
    legacy_id = resolved['plan_id']
    resolved.update(plan_id=preview['plan_id'], conversions=analysis,
                    analysis_id=hashlib.sha256(json.dumps(
                        [legacy_id, analysis], sort_keys=True).encode()).hexdigest())
    return resolved, legacy_id


def migration_plan(database, structure, *, analyze=False, allow_removals=False, force=False,
                   backup=False, ignore_constraint_name=True):
    """Preview structural changes. With analyze=True also fingerprint the conversion counts."""
    if getattr(database, 'engine', 'python') == 'rust':
        return database.migrationPlan(structure, analyze=analyze, allow_removals=allow_removals,
                                      force=force, backup=backup,
                                      ignore_constraint_name=ignore_constraint_name)
    migrator, plan = _prepare(database, structure, allow_removals, force=force, backup=backup,
                              ignore_constraint_name=ignore_constraint_name, collect=True)
    _structural_plan(migrator, plan)
    if analyze and migrator._conversion_checks.tables:
        return _resolve(migrator, plan, force)[0]
    return plan


def plan_migration(database, structure, *, allow_removals=False, force=False, backup=False,
                   ignore_constraint_name=True):
    """Validate and plan a normalized dict/JSON document without executing DDL.

    ``force`` converts a filled column whose values may not convert (they
    become NULL); ``backup`` keeps the old values in a backup column and
    implies ``force``; ``ignore_constraint_name`` ignores constraint and
    index name differences (see :class:`SqlMigrator`). ``empty`` is False
    when SQL is planned or a generated expression changed.
    """
    if getattr(database, 'engine', 'python') == 'rust':
        raise SqlMigrationError("plan_migration is not available with engine='rust'; use migration_plan")
    warnings.warn('plan_migration is deprecated; use migration_plan(..., analyze=True)',
                  DeprecationWarning, stacklevel=2)
    return _prepare(database, structure, allow_removals, force=force, backup=backup,
                    ignore_constraint_name=ignore_constraint_name)[1]


def apply_migration(database, structure, *, expected_plan, allow_removals=False, force=False,
                    backup=False, ignore_constraint_name=True):
    """Replan, require the reviewed identifier, apply and verify convergence.

    The options are those of :func:`plan_migration`. Unsupported operations
    prevent execution. Database creation is a separate operation; atomicity
    and failures follow the underlying adapter contract. ``backups`` is the
    report of :meth:`SqlMigrator.verifyConversionBackups`: the backup columns
    kept because values were lost or could not be verified. With a backup
    column kept, the post-apply comparison runs without removals, which
    would drop it. ``verified`` reports that comparison, not transactional
    rollback.
    """
    if getattr(database, 'engine', 'python') == 'rust':
        raise SqlMigrationError("apply_migration is not available with engine='rust'; use migrate")
    warnings.warn('apply_migration is deprecated; use migrate(..., expected_plan=plan)',
                  DeprecationWarning, stacklevel=2)
    if not isinstance(expected_plan, str) or not expected_plan:
        raise StaleMigrationPlan('A reviewed plan identifier is required')
    return _migrate(database, structure, expected_plan, allow_removals, force, backup,
                    ignore_constraint_name, legacy=True)


def migrate(database, structure, *, expected_plan=None, allow_removals=False, force=False,
            backup=False, ignore_constraint_name=True):
    """Plan and execute now, optionally requiring a previously reviewed plan.

    Pass a plan dictionary or its identifier. Only freshly generated SQL is
    executed. The result has the same fields as :func:`apply_migration`.
    """
    if getattr(database, 'engine', 'python') == 'rust':
        return database.migrate(structure, expected_plan=expected_plan, allow_removals=allow_removals,
                                force=force, backup=backup, ignore_constraint_name=ignore_constraint_name)
    return _migrate(database, structure, expected_plan, allow_removals, force, backup,
                    ignore_constraint_name, legacy=False)


def _migrate(database, structure, expected_plan, allow_removals, force, backup,
             ignore_constraint_name, *, legacy):
    migrator, preview = _prepare(database, structure, allow_removals, force=force, backup=backup,
                                 ignore_constraint_name=ignore_constraint_name, collect=True)
    _structural_plan(migrator, preview)
    reviewed = expected_plan.get('plan_id') if isinstance(expected_plan, dict) else expected_plan
    checks = migrator._conversion_checks
    transaction = getattr(database.adapter, 'conversion_transaction', None)
    if expected_plan is not None and (not isinstance(reviewed, str) or not reviewed):
        raise StaleMigrationPlan('A reviewed plan identifier is required')
    scope = transaction(checks.tables) if transaction and checks.tables else nullcontext()
    with scope as connection:
        plan = preview
        legacy_id = plan['plan_id']
        if checks.tables:
            plan, legacy_id = _resolve(migrator, preview, force, connection)
        if expected_plan is not None:
            accepted = (legacy_id,) if legacy else (plan['plan_id'], legacy_id)
            if reviewed not in accepted:
                raise StaleMigrationPlan('The migration plan changed; request and review a new plan')
            if (isinstance(expected_plan, dict) and 'analysis_id' in expected_plan
                    and expected_plan['analysis_id'] != plan.get('analysis_id')):
                raise StaleMigrationPlan('The reviewed conversion analysis changed')
        if legacy:
            plan = {k: v for k, v in plan.items() if k not in ('conversions', 'analysis_id')}
            plan['plan_id'] = legacy_id
        if plan['skipped']:
            raise UnsupportedMigration('; '.join(plan['skipped']))
        execution = migrator.applyChanges()
        backups = migrator.verifyConversionBackups()

    if plan['empty'] and not execution['phases_applied'] and not (force or backup):
        remaining = copy.deepcopy(plan)
    else:
        verifier = SqlMigrator(database, removeDisabled=not allow_removals or bool(backups),
                               ignore_constraint_name=ignore_constraint_name)
        verifier.ormStructure = migrator._source_structure
        if not legacy:
            verifier._conversion_checks = ConversionChecks()
        remaining = _build_plan(verifier)
        if not legacy:
            _structural_plan(verifier, remaining)
    return {
        **plan, 'execution': execution, 'warnings': list(migrator.warnings),
        'backups': backups,
        'verified': remaining['empty'] and not remaining['skipped'],
        'remaining': remaining,
    }
