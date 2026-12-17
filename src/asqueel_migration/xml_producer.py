# Copyright (c) 2025 Softwell Srl, Milano, Italy
# SPDX-License-Identifier: Apache-2.0

"""
xml_producer.py - normalized JSON from a clean SQL-model XML
============================================================

Reads an XML document conforming to ``schemas/sql_model-1.0.xsd`` (the
natural, GUI-friendly form of the physical plane) and projects it into the
normalized migrator JSON, reusing the :mod:`structures` factories. This is
the producer for those who describe a database in XML — e.g. an XSD-driven
editor — instead of through an ORM.

Normalization rules applied (producer-guide, physical plane):

- varchar min:max sizes normalize to ``0:max`` (the database has no minimum);
- pkey columns get ``notnull='_auto_'``; a single-column PK drops a
  redundant ``unique``;
- an ``indexed`` column generates an index (``indexed`` is not a column
  attribute in the contract, so it never reaches the column JSON);
- FK / UNIQUE / index names are the structural hashes computed by the
  factories; boolean attributes arrive as XML strings and are coerced.

Covers the same constructs as the JSON producer: multi-column FK (a
table-level ``<relation>`` with ordered ``<to>`` children), per-column index
sort order and WITH options (``<column>``/``<option>`` children), event
triggers (root ``<event_trigger>``) and optional readable names.

Not yet (raises or skipped, noted for later): FK supporting-index defaults;
``related_columns`` defaulting to the target pkey when a single-column ``to``
omits the column (a two-part ``to`` raises).
"""

import xml.etree.ElementTree as ET
from pathlib import Path

from .structures import (
    COL_JSON_KEYS,
    new_column_item,
    new_constraint_item,
    new_event_trigger_item,
    new_extension_item,
    new_function_item,
    new_index_item,
    new_relation_item,
    new_schema_item,
    new_structure_root,
    new_table_item,
    new_trigger_item,
    normalize_column_size,
)

NS = "urn:genro:sql-model:1.0"


def _tag(elem):
    """Local tag name, namespace stripped."""
    return elem.tag.split("}")[-1]


def _bool(value):
    """Coerce an XML boolean lexical value to a Python bool."""
    return value is not None and value.lower() in ("true", "1")


def _options(elem):
    """Collect ``<option key= value=>`` children into a key->value dict."""
    return {opt.get("key"): opt.get("value")
            for opt in elem if _tag(opt) == "option"}


class XmlStructureProducer:
    """Project a clean SQL-model XML into the normalized migrator JSON."""

    def __init__(self, xml_text):
        self.root = ET.fromstring(xml_text)
        if _tag(self.root) != "db":
            raise ValueError(f"root element must be <db>, got <{_tag(self.root)}>")

    @classmethod
    def from_file(cls, path):
        """Build a producer from an XML file path."""
        return cls(Path(path).read_text(encoding="utf-8"))

    def get_json_struct(self):
        """Build the complete normalized JSON structure from the XML."""
        structure = new_structure_root(self.root.get("name"))
        root = structure["root"]
        if "program_prefix" in self.root.attrib:
            root["program_prefix"] = self.root.get("program_prefix")
        for elem in self.root:
            tag = _tag(elem)
            if tag == "schema":
                self._fill_schema(root, elem)
            elif tag == "extension":
                name = elem.get("name")
                root["extensions"][name] = new_extension_item(name)
            elif tag == "event_trigger":
                self._add_event_trigger(root, elem)
        return structure

    def _add_event_trigger(self, root, elem):
        name = elem.get("name")
        item = new_event_trigger_item(name)
        item["attributes"].update(_options(elem))
        root["event_triggers"][name] = item

    def _fill_schema(self, root, schema_elem):
        schema_name = schema_elem.get("name")
        root["schemas"][schema_name] = new_schema_item(schema_name)
        if _bool(schema_elem.get("manage_functions")):
            root["schemas"][schema_name]["functions"] = {}
        for table_elem in schema_elem:
            if _tag(table_elem) == "function":
                attrs = dict(table_elem.attrib)
                name = attrs.pop("name")
                attrs["body"] = table_elem.text or ""
                item = new_function_item(schema_name, name, attrs)
                functions = root["schemas"][schema_name].setdefault("functions", {})
                if item["entity_name"] in functions:
                    raise ValueError(f"Duplicate function {name}")
                functions[item["entity_name"]] = item
            if _tag(table_elem) == "table":
                self._fill_table(root, schema_name, table_elem)

    def _fill_table(self, root, schema_name, table_elem):
        table_name = table_elem.get("name")
        table = new_table_item(schema_name, table_name)
        pkey = table_elem.get("pkey")
        if pkey:
            table["attributes"]["pkeys"] = pkey
        if table_elem.get("comment"):
            table["attributes"]["comment"] = table_elem.get("comment")
        root["schemas"][schema_name]["tables"][table_name] = table

        pkey_cols = pkey.split(",") if pkey else []
        if _bool(table_elem.get("manage_triggers")):
            table["triggers"] = {}
        for child in table_elem:
            tag = _tag(child)
            if tag == "column":
                self._fill_column(table, schema_name, table_name, child, pkey_cols)
            elif tag == "relation":  # table-level (multi-column) FK
                columns = child.get("columns").split(",")
                self._add_relation(table, schema_name, table_name, columns, child)
            elif tag == "trigger":
                attrs = dict(child.attrib)
                name = attrs.pop("name")
                attrs["events"] = attrs["events"].split()
                attrs["arguments"] = [arg.text or "" for arg in child if _tag(arg) == "argument"]
                hook = next((arg.text for arg in child if _tag(arg) == "on_change_sql"), None)
                triggers = table.setdefault("triggers", {})
                if name in triggers:
                    raise ValueError(f"Duplicate trigger {name}")
                triggers[name] = new_trigger_item(schema_name, table_name, name, attrs, on_change_sql=hook)
            elif tag == "constraint":
                self._fill_constraint(table, schema_name, table_name, child)
            elif tag == "index":
                self._add_index(table, schema_name, table_name, child)

    def _fill_column(self, table, schema_name, table_name, col_elem, pkey_cols):
        name = col_elem.get("name")
        attrs = {k: col_elem.get(k) for k in COL_JSON_KEYS
                 if col_elem.get(k) is not None}
        if "notnull" in attrs:
            attrs["notnull"] = _bool(attrs["notnull"])
        if "unique" in attrs:
            attrs["unique"] = _bool(attrs["unique"])
        if "dtype" not in attrs:  # producer-guide default
            attrs["dtype"] = "A" if attrs.get("size") else "T"
        if "size" in attrs:
            attrs["size"] = normalize_column_size(attrs["dtype"], attrs["size"])
        if name in pkey_cols:
            attrs["notnull"] = "_auto_"
            if len(pkey_cols) == 1:
                attrs.pop("unique", None)
        table["columns"][name] = new_column_item(
            schema_name, table_name, name, attributes=attrs
        )

        relation = next((c for c in col_elem if _tag(c) == "relation"), None)
        if relation is not None:
            self._add_relation(table, schema_name, table_name, [name], relation)
        # 'indexed' is a flag, not a column attribute: it generates an index.
        if _bool(col_elem.get("indexed")) and name not in pkey_cols:
            self._add_column_index(table, schema_name, table_name, name)

    def _add_relation(self, table, schema_name, table_name, columns, rel_elem):
        related_schema, related_table, related_columns = self._relation_target(rel_elem)
        attrs = {
            "related_schema": related_schema,
            "related_table": related_table,
            "related_columns": related_columns,
            "constraint_type": "FOREIGN KEY",
        }
        for key in ("on_delete", "on_update"):
            if rel_elem.get(key):
                attrs[key] = rel_elem.get(key)
        for key in ("deferrable", "initially_deferred"):
            if _bool(rel_elem.get(key)):
                attrs[key] = True
        item = new_relation_item(schema_name, table_name, columns, attributes=attrs,
                                 constraint_name=rel_elem.get("name"))
        table["relations"][item["entity_name"]] = item

    def _relation_target(self, rel_elem):
        """Resolve the FK target as (related_schema, related_table, columns).

        Single-column form: the ``to="schema.table.column"`` attribute.
        Multi-column form: ordered ``<to schema table column>`` children, all
        in the same target table.
        """
        to_children = [c for c in rel_elem if _tag(c) == "to"]
        if to_children:
            first = to_children[0]
            return (first.get("schema"), first.get("table"),
                    [c.get("column") for c in to_children])
        parts = rel_elem.get("to").split(".")
        if len(parts) != 3:
            raise NotImplementedError(
                f"relation 'to={rel_elem.get('to')}': target must be "
                "schema.table.column (pkey defaulting not yet implemented)"
            )
        related_schema, related_table, related_column = parts
        return related_schema, related_table, [related_column]

    def _fill_constraint(self, table, schema_name, table_name, elem):
        if elem.get("type") == "CHECK":
            item = new_constraint_item(
                schema_name, table_name, None, "CHECK",
                constraint_name=elem.get("name"),
                check_clause=elem.get("check_clause"),
            )
        else:
            item = new_constraint_item(
                schema_name, table_name, elem.get("columns").split(","), "UNIQUE",
                constraint_name=elem.get("name"),
            )
        table["constraints"][item["entity_name"]] = item

    def _add_index(self, table, schema_name, table_name, elem):
        col_children = [c for c in elem if _tag(c) == "column"]
        if col_children:  # ordered children carry per-column sort
            columns = {c.get("name"): c.get("sort") for c in col_children}
        else:  # compact form: all default sort
            columns = dict.fromkeys(elem.get("columns").split(","))
        attrs = {"columns": columns}
        opclasses = {c.get("name"): c.get("opclass") for c in col_children if "opclass" in c.attrib}
        if opclasses:
            attrs["opclasses"] = opclasses
        if _bool(elem.get("unique")):
            attrs["unique"] = True
        for key in ("method", "where", "tablespace"):
            if elem.get(key):
                attrs[key] = elem.get(key)
        with_options = _options(elem)
        if with_options:
            attrs["with_options"] = with_options
        self._store_index(table, schema_name, table_name, list(columns),
                          attrs, elem.get("name"))

    def _add_column_index(self, table, schema_name, table_name, column_name):
        """Index generated by a column's ``indexed="true"`` flag."""
        self._store_index(table, schema_name, table_name, [column_name],
                          {"columns": {column_name: None}}, None)

    def _store_index(self, table, schema_name, table_name, columns, attrs, name):
        item = new_index_item(schema_name, table_name, columns,
                              attributes=attrs, index_name=name)
        table["indexes"][item["entity_name"]] = item


def struct_to_xml(structure, indent=True):
    """Inverse of :class:`XmlStructureProducer`: normalized JSON → natural XML.

    De-normalizes so the XML can go back into the editor: a relation's source
    column hosts a ``<relation to="schema.table.column"/>``; hashed names
    (``fk_``/``cst_``/``idx_``) are dropped from the natural form (the producer
    regenerates them), so ``XML → JSON → XML → JSON`` round-trips to the same
    JSON. Feeds the round-trip: a DB introspected to JSON becomes editable XML.

    Multi-column relations are emitted as table-level ``<relation>`` with
    ordered ``<to>`` children; indexes with per-column sort or WITH options use
    the expanded ``<column>``/``<option>`` child form; event triggers become
    root ``<event_trigger>`` elements.
    """
    root = structure["root"]
    ET.register_namespace("", NS)
    db = ET.Element(f"{{{NS}}}db", {"name": root.get("entity_name", "")})
    if "program_prefix" in root:
        db.set("program_prefix", root["program_prefix"])
    for schema_name, schema in root.get("schemas", {}).items():
        s_el = ET.SubElement(db, f"{{{NS}}}schema", {"name": schema_name})
        if schema.get("functions") == {}:
            s_el.set("manage_functions", "true")
        for signature, function in schema.get("functions", {}).items():
            attrs = dict(function["attributes"])
            body = attrs.pop("body")
            identity = attrs.get("identity_arguments", attrs["arguments"])
            attrs["name"] = signature.removesuffix(f"({identity})")
            ET.SubElement(s_el, f"{{{NS}}}function", attrs).text = body
        for table_name, table in schema.get("tables", {}).items():
            t_attrs = {"name": table_name}
            table_attributes = table.get("attributes", {})
            if table_attributes.get("pkeys"):
                t_attrs["pkey"] = table_attributes["pkeys"]
            if table_attributes.get("comment"):
                t_attrs["comment"] = table_attributes["comment"]
            t_el = ET.SubElement(s_el, f"{{{NS}}}table", t_attrs)

            if table.get("triggers") == {}:
                t_el.set("manage_triggers", "true")
            for name, trigger in table.get("triggers", {}).items():
                attrs = dict(trigger["attributes"])
                attrs["name"] = name
                attrs["events"] = " ".join(attrs["events"])
                args = attrs.pop("arguments")
                trig = ET.SubElement(t_el, f"{{{NS}}}trigger", attrs)
                for arg in args:
                    ET.SubElement(trig, f"{{{NS}}}argument").text = arg
                if "on_change_sql" in trigger:
                    ET.SubElement(trig, f"{{{NS}}}on_change_sql").text = trigger["on_change_sql"]
            rel_by_col = {}
            multi_col_rels = []
            for rel in table.get("relations", {}).values():
                cols = rel["attributes"].get("columns") or []
                if len(cols) == 1:
                    rel_by_col[cols[0]] = rel["attributes"]
                else:
                    multi_col_rels.append((cols, rel["attributes"]))

            for col_name, col in table.get("columns", {}).items():
                c_attrs = {"name": col_name}
                for key, value in col.get("attributes", {}).items():
                    if key not in COL_JSON_KEYS:
                        continue
                    if value is True or value == "_auto_":
                        c_attrs[key if value is True else "notnull"] = "true"
                    else:
                        c_attrs[key] = str(value)
                c_el = ET.SubElement(t_el, f"{{{NS}}}column", c_attrs)
                rel = rel_by_col.get(col_name)
                if rel:
                    r_attrs = {"to": (f"{rel['related_schema']}."
                                      f"{rel['related_table']}."
                                      f"{rel['related_columns'][0]}")}
                    for key in ("on_delete", "on_update"):
                        if rel.get(key):
                            r_attrs[key] = rel[key]
                    ET.SubElement(c_el, f"{{{NS}}}relation", r_attrs)

            for cols, rel in multi_col_rels:
                r_attrs = {"columns": ",".join(cols)}
                for key in ("on_delete", "on_update"):
                    if rel.get(key):
                        r_attrs[key] = rel[key]
                r_el = ET.SubElement(t_el, f"{{{NS}}}relation", r_attrs)
                for target in rel.get("related_columns") or []:
                    ET.SubElement(r_el, f"{{{NS}}}to", {
                        "schema": rel["related_schema"],
                        "table": rel["related_table"],
                        "column": target})

            for constraint in table.get("constraints", {}).values():
                a = constraint["attributes"]
                c_attrs = {"name": a["constraint_name"],
                           "type": a["constraint_type"]}
                if a["constraint_type"] == "CHECK":
                    c_attrs["check_clause"] = a["check_clause"]
                else:
                    c_attrs["columns"] = ",".join(a.get("columns") or [])
                ET.SubElement(t_el, f"{{{NS}}}constraint", c_attrs)

            for index in table.get("indexes", {}).values():
                a = index["attributes"]
                columns = a.get("columns") or {}
                with_options = a.get("with_options") or {}
                i_attrs = {"name": a["index_name"]}
                if a.get("unique"):
                    i_attrs["unique"] = "true"
                for key in ("method", "where", "tablespace"):
                    if a.get(key):
                        i_attrs[key] = a[key]
                opclasses = a.get("opclasses", {})
                if any(columns.values()) or with_options or opclasses:
                    i_el = ET.SubElement(t_el, f"{{{NS}}}index", i_attrs)
                    for col_name, sort in columns.items():
                        c = {"name": col_name}
                        if col_name in opclasses:
                            c["opclass"] = opclasses[col_name]
                        if sort:
                            c["sort"] = sort
                        ET.SubElement(i_el, f"{{{NS}}}column", c)
                    for key, value in with_options.items():
                        ET.SubElement(i_el, f"{{{NS}}}option",
                                      {"key": key, "value": str(value)})
                else:
                    i_attrs["columns"] = ",".join(columns)
                    ET.SubElement(t_el, f"{{{NS}}}index", i_attrs)

    for ext_name in root.get("extensions", {}):
        ET.SubElement(db, f"{{{NS}}}extension", {"name": ext_name})

    for trigger_name, trigger in root.get("event_triggers", {}).items():
        et_el = ET.SubElement(db, f"{{{NS}}}event_trigger", {"name": trigger_name})
        for key, value in trigger.get("attributes", {}).items():
            ET.SubElement(et_el, f"{{{NS}}}option", {"key": key, "value": value})

    if indent:
        ET.indent(db)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(db, encoding="unicode")
