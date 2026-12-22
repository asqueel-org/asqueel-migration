Asqueel Migration
=================

.. image:: ../assets/branding/asqueel-migration-primary.svg
   :alt: Asqueel Migration
   :width: 300px

An autonomous Python library for SQL schema migrations: compare a
normalized JSON description of a database (the contract) against a live
database and generate or apply the realignment SQL. ORM-agnostic by
design — any producer that emits the JSON contract can drive it.

Supported dialects: PostgreSQL, SQLite, DuckDB, MySQL, MSSQL.

The producer guide covers normalized input, reviewed ``migration_plan`` /
``migrate`` execution, connection ownership and the PostgreSQL CLI.
HTTP, OpenAPI, MCP and backup/restore belong to the separate
`Asqueel DB Manager <https://github.com/asqueel-org/asqueel-dbmanager>`_ application.

Optional Rust engine
--------------------

Python is the default. Install the separate 0.5.x engine on supported platforms
with the following command.

.. code-block:: bash

   python -m pip install "asqueel-migration[rust]"

Choose the engine for each database with
``database_for("sqlite", {"dbname": "app.db"}, engine="rust")``.
The ``all`` extra excludes Rust.

.. toctree::
   :maxdepth: 2
   :caption: Contents

   producer_guide
   capabilities
   known_limits
   maintenance
