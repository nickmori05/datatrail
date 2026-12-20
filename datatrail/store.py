"""SQLite storage for datasets, imports and records, and the queries that compare them."""

from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3

from .compare import compare, iter_changes, key_history, merge_by_key, without
from .errors import Conflict, InvalidInput, NotFound
from .ingest import DELIMITERS, ISSUE_CODES, parse_csv
from .rules import RULE_NAMES, check_ranges, parse_column_types, parse_rules, saved_rules
from .summary import dataset_summary
from .verify import verify_import
from .versions import select_versions


CHANGE_KINDS = ("added", "removed", "changed")
DEFAULT_DATABASE = ".local/datatrail.sqlite3"
# Records read per query when comparing snapshots, which bounds the memory a diff or export needs.
RECORD_BATCH = 1000
IMPORT_FIELDS = """i.id, d.name AS dataset, d.key_column, d.column_types_json, d.rules_json, d.ignored_columns_json,
    i.version, i.source_name, i.sha256, i.imported_at, i.delimiter, i.headers_json, i.row_count, i.accepted_count,
    i.rejected_count"""
# Columns added after the first release. Older databases gain them, with their defaults, on startup. The
# optional statement then fills the new column from existing data, in the same transaction.
ADDED_COLUMNS = (("datasets", "column_types_json", "TEXT NOT NULL DEFAULT '{}'", None),
                 ("records", "invalid_columns_json", "TEXT NOT NULL DEFAULT '[]'", None),
                 ("datasets", "rules_json", "TEXT NOT NULL DEFAULT '{}'", None),
                 # Before value rules, a column could only be invalid because it failed its type.
                 ("records", "failed_rules_json", "TEXT NOT NULL DEFAULT '{}'",
                  """UPDATE records SET failed_rules_json = (SELECT json_group_object(value, json_array('type'))
                     FROM json_each(records.invalid_columns_json)) WHERE invalid_columns_json <> '[]'"""),
                 # Every import before delimiters were configurable was read as comma-separated.
                 ("imports", "delimiter", "TEXT NOT NULL DEFAULT 'comma'", None),
                 # Datasets saved before ignored columns could be stored start with none.
                 ("datasets", "ignored_columns_json", "TEXT NOT NULL DEFAULT '[]'", None))


def default_database() -> Path:
    """The database path from DATATRAIL_DB, or the local default relative to the working directory."""
    return Path(os.environ.get("DATATRAIL_DB", DEFAULT_DATABASE))


def check_page(limit: int, offset: int):
    """Reject pagination values outside the documented bounds."""
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise InvalidInput("Limit must be between 1 and 1000.")
    if type(offset) is not int or offset < 0:
        raise InvalidInput("Offset must be a nonnegative integer.")


def change_kinds(kinds) -> list[str]:
    """Validate requested change kinds; none means all of them. Returns them in canonical order."""
    if not kinds:
        return list(CHANGE_KINDS)
    if any(kind not in CHANGE_KINDS for kind in kinds):
        raise InvalidInput("Change kinds must be added, removed or changed.")
    return [kind for kind in CHANGE_KINDS if kind in kinds]


def issue_codes(codes) -> list[str]:
    """Validate requested issue codes and return them in canonical order."""
    if any(code not in ISSUE_CODES for code in codes):
        raise InvalidInput(f"Issue codes must be one of {', '.join(ISSUE_CODES)}.")
    return [code for code in ISSUE_CODES if code in codes]


def record_filter(flagged=False, issues=None, columns=None, rules=None) -> tuple[str, list]:
    """SQL conditions and parameters that keep the records `records` lists for these filters.

    `issues` keeps records with any of those issue codes. `columns` and `rules` keep records that broke a rule
    in one of the columns, one of the rules in any column, or with both, one of the rules in one of the columns.
    Any filter keeps only flagged records. Columns must already be checked against the import's headers.
    """
    issues = issue_codes(issues or [])
    rules = rule_names(rules or [])
    columns = columns or []
    if not (flagged or issues or columns or rules):
        return "", []
    condition, params = "AND issue_count > 0", []
    if issues:
        # Rows matching any requested code are listed once, in source order.
        condition += f" AND EXISTS (SELECT 1 FROM json_each(issues_json) WHERE value IN ({marks(issues)}))"
        params += issues
    if columns or rules:
        # failed_rules_json maps each failing column to the rules it broke, so a row matches when one entry does.
        clauses = []
        if columns:
            clauses.append(f"failed.key IN ({marks(columns)})")
            params += columns
        if rules:
            clauses.append(f"EXISTS (SELECT 1 FROM json_each(failed.value) WHERE value IN ({marks(rules)}))")
            params += rules
        condition += f" AND EXISTS (SELECT 1 FROM json_each(failed_rules_json) failed WHERE {' AND '.join(clauses)})"
    return condition, params


def marks(values) -> str:
    """One SQL placeholder per value, separated by commas."""
    return ", ".join("?" * len(values))


def rule_names(names) -> list[str]:
    """Validate requested rule names and return them in the order `failed_rules` reports them."""
    if any(name not in RULE_NAMES for name in names):
        raise InvalidInput(f"Rules must be one of {', '.join(RULE_NAMES)}.")
    return [name for name in RULE_NAMES if name in names]


def filter_columns(columns, headers: list[str]) -> list[str]:
    """Trim requested column names and check each is one of the import's columns, so a typo is not an empty list."""
    if isinstance(columns, str):
        raise InvalidInput("Columns must be a list of names.")
    names = sorted({column.strip() if isinstance(column, str) else column for column in columns or []})
    for name in names:
        if not isinstance(name, str) or not name:
            raise InvalidInput("Column names must be nonempty strings.")
        if name not in headers:
            raise InvalidInput(f"Column '{name}' is not one of this import's columns.")
    return names


def import_dict(row) -> dict:
    """Turn an import row into its JSON shape."""
    result = dict(row)
    result["headers"] = json.loads(result.pop("headers_json"))
    result["column_types"] = json.loads(result.pop("column_types_json"))
    result["rules"] = saved_rules(json.loads(result.pop("rules_json")))
    result["ignored_columns"] = json.loads(result.pop("ignored_columns_json"))
    return result


def record_dict(row) -> dict:
    """Turn a record row into its JSON shape, decoding the stored JSON columns."""
    result = dict(row)
    for name in ("raw", "data", "issues", "invalid_columns", "failed_rules"):
        value = result.pop(f"{name}_json")
        result[name] = json.loads(value) if value is not None else None
    result.pop("issue_count", None)
    return result


class Store:
    """All reads and writes for one SQLite database file. Each call opens its own connection."""

    def __init__(self, database: Path):
        self.database = Path(database)

    def connect(self):
        """Open a connection with row access by column name and foreign keys enforced."""
        connection = sqlite3.connect(self.database, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self):
        """Create the database and tables if needed, and add columns missing from older databases."""
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as connection:
            connection.executescript(Path(__file__).with_name("schema.sql").read_text())
            connection.execute("BEGIN IMMEDIATE")
            for table, column, definition, backfill in ADDED_COLUMNS:
                if column not in {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                    if backfill:
                        connection.execute(backfill)
            connection.commit()

    def _import(self, connection, identifier: int) -> dict:
        """Import details with per-code issue counts, or NotFound."""
        row = connection.execute(
            f"SELECT {IMPORT_FIELDS} FROM imports i JOIN datasets d ON d.id = i.dataset_id WHERE i.id = ?",
            (identifier,),
        ).fetchone()
        if row is None:
            raise NotFound(f"Import {identifier} does not exist.")
        result = import_dict(row)
        # Break flagged rows down by issue code; a row counts once for each code it carries.
        counts = dict(connection.execute(
            """SELECT j.value, COUNT(*) FROM records r, json_each(r.issues_json) j
               WHERE r.import_id = ? AND r.issue_count > 0 GROUP BY j.value""", (identifier,)
        ).fetchall())
        result["issue_counts"] = {code: counts.get(code, 0) for code in ISSUE_CODES}
        return result

    def import_csv(self, dataset: str, key_column: str, content: bytes, source_name: str, column_types=None,
                   required=None, allowed=None, patterns=None, minimum=None, maximum=None,
                   delimiter="comma") -> dict:
        """Save a CSV file as the dataset's next version, or return the existing import for identical bytes.

        The dataset is created on first use with this key column, column types and value rules (`required`,
        `allowed`, `patterns`, `minimum` and `maximum`, see `parse_rules`); later imports must match them.
        The `delimiter` belongs to the file, not the dataset, so each import may use a different one.
        Identical bytes with those same settings and delimiter return the saved import (`replayed` true)
        without parsing the file again. A different key column, types or rules is a conflict even when the
        bytes match, and so is the same file with another delimiter.
        """
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", dataset):
            raise InvalidInput("Dataset names must be 1–64 letters, digits, hyphens or underscores, "
                               "starting with a letter or digit.")
        if not source_name or len(source_name) > 255 or any(ord(char) < 32 for char in source_name):
            raise InvalidInput("Source name must be 1–255 characters without control characters.")
        # Omitted column types or value rules mean "use the dataset's saved ones"; a new dataset then has none.
        types = parse_column_types(column_types) if column_types else None
        given = (required or [], allowed or [], patterns or [], minimum or [], maximum or [])
        rules = parse_rules(*given) if any(given) else None
        if delimiter not in DELIMITERS:
            raise InvalidInput(f"Delimiters must be one of {', '.join(DELIMITERS)}.")
        # An exact retry is decided from the saved hash before the file is parsed. Parsing would throw its
        # result away, and taking the write lock here would wait out any import already in progress.
        digest = hashlib.sha256(content).hexdigest()
        saved = None
        with closing(self.connect()) as connection:
            row = connection.execute(
                "SELECT id, key_column, column_types_json, rules_json FROM datasets WHERE name = ?", (dataset,)
            ).fetchone()
            if row is not None:
                saved = {"id": row["id"], "key_column": row["key_column"],
                         "column_types": json.loads(row["column_types_json"]),
                         "rules": saved_rules(json.loads(row["rules_json"]))}
                if rules is not None:
                    # Bounds are checked and spelled one way once types are known, so equal ranges compare equal.
                    rules = check_ranges(types if types is not None else saved["column_types"], rules)
                same_settings = (saved["key_column"] == key_column
                                 and (types is None or types == saved["column_types"])
                                 and (rules is None or rules == saved["rules"]))
                if same_settings:
                    previous = connection.execute(
                        "SELECT id, version, delimiter FROM imports WHERE dataset_id = ? AND sha256 = ?",
                        (saved["id"], digest),
                    ).fetchone()
                    if previous is not None:
                        # The same bytes split on another character are different records, not a retry.
                        if previous["delimiter"] != delimiter:
                            raise Conflict(f"This file was already imported as version {previous['version']} "
                                           f"with the {previous['delimiter']} delimiter.")
                        return {**self._import(connection, previous["id"]), "replayed": True}
        if types is None:
            types = saved["column_types"] if saved else {}
        if rules is None:
            rules = saved["rules"] if saved else saved_rules({})
        rules = check_ranges(types, rules)
        headers, rows = parse_csv(content, key_column, types, rules, delimiter)
        accepted = sum(not row.issues for row in rows)
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute("SELECT * FROM datasets WHERE name = ?", (dataset,)).fetchone()
            if existing is None:
                dataset_id = connection.execute(
                    "INSERT INTO datasets (name, key_column, column_types_json, rules_json) VALUES (?, ?, ?, ?)",
                    (dataset, key_column, json.dumps(types), json.dumps(rules)),
                ).lastrowid
            else:
                if existing["key_column"] != key_column:
                    raise Conflict("A dataset's key column cannot change. Use a new dataset name.")
                if json.loads(existing["column_types_json"]) != types:
                    raise Conflict("A dataset's column types cannot change. Use a new dataset name.")
                if saved_rules(json.loads(existing["rules_json"])) != rules:
                    raise Conflict("A dataset's value rules cannot change. Use a new dataset name.")
                dataset_id = existing["id"]
            previous = connection.execute(
                "SELECT id, version, delimiter FROM imports WHERE dataset_id = ? AND sha256 = ?", (dataset_id, digest)
            ).fetchone()
            if previous is not None:
                # The same bytes split on another character are different records, not a retry.
                if previous["delimiter"] != delimiter:
                    raise Conflict(f"This file was already imported as version {previous['version']} with the "
                                   f"{previous['delimiter']} delimiter.")
                return {**self._import(connection, previous["id"]), "replayed": True}
            version = connection.execute(
                "SELECT COALESCE(MAX(version), 0) + 1 FROM imports WHERE dataset_id = ?", (dataset_id,)
            ).fetchone()[0]
            identifier = connection.execute(
                """INSERT INTO imports (dataset_id, version, source_name, sha256, imported_at,
                   headers_json, row_count, accepted_count, rejected_count, source, delimiter)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (dataset_id, version, source_name, digest, datetime.now(UTC).isoformat(),
                 json.dumps(headers), len(rows), accepted, len(rows) - accepted, content, delimiter),
            ).lastrowid
            connection.executemany(
                """INSERT INTO records (import_id, number, source_line, entity_key, raw_json,
                   data_json, issues_json, issue_count, invalid_columns_json, failed_rules_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                ((identifier, row.number, row.line, row.key, json.dumps(row.raw),
                  json.dumps(row.data) if row.data is not None else None, json.dumps(row.issues),
                  len(row.issues), json.dumps(row.invalid), json.dumps(row.failed)) for row in rows),
            )
            return {**self._import(connection, identifier), "replayed": False}

    def datasets(self, limit=100, offset=0) -> list[dict]:
        """List datasets by name with their import count and latest version."""
        check_page(limit, offset)
        with closing(self.connect()) as connection:
            return [{**dict(row), "column_types": json.loads(row["column_types"]),
                     "rules": saved_rules(json.loads(row["rules"])),
                     "ignored_columns": json.loads(row["ignored_columns"])} for row in connection.execute(
                """SELECT d.name, d.key_column, d.column_types_json AS column_types, d.rules_json AS rules,
                   d.ignored_columns_json AS ignored_columns, COUNT(i.id) AS import_count,
                   MAX(i.version) AS latest_version
                   FROM datasets d LEFT JOIN imports i ON i.dataset_id = d.id
                   GROUP BY d.id ORDER BY d.name LIMIT ? OFFSET ?""", (limit, offset)
            )]

    def imports(self, dataset: str, limit=100, offset=0) -> list[dict]:
        """List a dataset's imports, newest version first."""
        check_page(limit, offset)
        with closing(self.connect()) as connection:
            self._dataset(connection, dataset)
            return [import_dict(row) for row in connection.execute(
                f"""SELECT {IMPORT_FIELDS} FROM imports i JOIN datasets d ON d.id = i.dataset_id
                    WHERE d.name = ? ORDER BY i.version DESC LIMIT ? OFFSET ?""", (dataset, limit, offset)
            )]

    def summary(self, dataset: str, limit=100, offset=0, ignore=None, defaults=True) -> dict:
        """A dataset's settings, version counts and a page of per-version quality and change counts, newest first.

        Columns in `ignore` are left out of each version's schema and change counts, together with the dataset's
        saved defaults unless `defaults` is false.
        """
        check_page(limit, offset)
        with closing(self.connect()) as connection:
            return dataset_summary(connection, dataset, limit, offset,
                                   self._ignored(connection, dataset, ignore, defaults))

    def verify(self, dataset: str, limit=100, offset=0) -> dict:
        """Check a page of a dataset's imports, newest first, against their saved source bytes.

        Each import's SHA-256 is recomputed and its source parsed again with the dataset's rules; any header,
        count or record that differs from what was saved is listed in its `problems`.
        """
        check_page(limit, offset)
        with closing(self.connect()) as connection:
            self._dataset(connection, dataset)
            settings = connection.execute(
                "SELECT key_column, column_types_json, rules_json FROM datasets WHERE name = ?", (dataset,)
            ).fetchone()
            identifiers = [row["id"] for row in connection.execute(
                """SELECT i.id FROM imports i JOIN datasets d ON d.id = i.dataset_id WHERE d.name = ?
                   ORDER BY i.version DESC LIMIT ? OFFSET ?""", (dataset, limit, offset))]
        types = json.loads(settings["column_types_json"])
        rules = saved_rules(json.loads(settings["rules_json"]))
        results = []
        for identifier in identifiers:
            # One source at a time, each on a short connection, so memory and locks stay bounded.
            with closing(self.connect()) as connection:
                row = connection.execute(
                    """SELECT id, version, source_name, sha256, imported_at, headers_json, row_count, accepted_count,
                       rejected_count, source, delimiter FROM imports WHERE id = ?""", (identifier,)).fetchone()
            saved = {name: row[name] for name in row.keys() if name not in ("headers_json", "source", "delimiter")}
            saved["headers"] = json.loads(row["headers_json"])
            problems = verify_import(self.connect, saved, bytes(row["source"]), settings["key_column"], types, rules,
                                     RECORD_BATCH, row["delimiter"])
            results.append({name: saved[name] for name in ("id", "version", "source_name", "sha256", "imported_at")}
                           | {"verified": not problems, "problems": problems})
        failed = sum(not result["verified"] for result in results)
        return {"dataset": dataset, "checked": len(results), "failed": failed, "imports": results, "limit": limit,
                "offset": offset}

    def _dataset(self, connection, dataset: str):
        """Raise NotFound unless the dataset exists."""
        if connection.execute("SELECT id FROM datasets WHERE name = ?", (dataset,)).fetchone() is None:
            raise NotFound(f"Dataset '{dataset}' does not exist.")

    def _ignored(self, connection, dataset: str, ignore, defaults=True) -> list[str]:
        """Check columns to leave out of a comparison and return them trimmed and sorted.

        Saved default ignored columns are included unless `defaults` is false. Requested names are merged with
        those defaults. Each must appear in some version of the dataset, so a typo is an error rather than a
        no-op, and the key column cannot be ignored, since it is what records are matched by. Raises NotFound
        for an unknown dataset.
        """
        row = connection.execute(
            "SELECT id, key_column, ignored_columns_json FROM datasets WHERE name = ?", (dataset,)
        ).fetchone()
        if row is None:
            raise NotFound(f"Dataset '{dataset}' does not exist.")
        names = self._ignore_names(ignore)
        if defaults:
            names.update(json.loads(row["ignored_columns_json"]))
        if not names:
            return []
        if row["key_column"] in names:
            raise InvalidInput("The key column cannot be ignored; records are matched by it.")
        known = {name for (headers,) in connection.execute(
            "SELECT headers_json FROM imports WHERE dataset_id = ?", (row["id"],)) for name in json.loads(headers)}
        for name in sorted(names - known):
            raise InvalidInput(f"Column '{name}' is not in any version of dataset '{dataset}'.")
        return sorted(names)

    def _ignore_names(self, ignore) -> set[str]:
        """Trim requested ignored column names, or an empty set when none were given."""
        if not ignore:
            return set()
        if isinstance(ignore, str):
            raise InvalidInput("Ignored columns must be a list.")
        names = {name.strip() if isinstance(name, str) else "" for name in ignore}
        if "" in names:
            raise InvalidInput("Ignored columns must be nonempty column names.")
        return names

    def ignored_columns(self, dataset: str) -> dict:
        """A dataset's saved default ignored columns and the settings they sit beside."""
        with closing(self.connect()) as connection:
            row = connection.execute(
                """SELECT name, key_column, column_types_json, rules_json, ignored_columns_json
                   FROM datasets WHERE name = ?""", (dataset,)
            ).fetchone()
            if row is None:
                raise NotFound(f"Dataset '{dataset}' does not exist.")
            return {"dataset": row["name"], "key_column": row["key_column"],
                    "column_types": json.loads(row["column_types_json"]),
                    "rules": saved_rules(json.loads(row["rules_json"])),
                    "ignored_columns": json.loads(row["ignored_columns_json"])}

    def set_ignored_columns(self, dataset: str, ignore=None) -> dict:
        """Replace a dataset's saved default ignored columns and return the updated settings.

        Names are checked the same way as a comparison's `ignore` list: each must appear in some version, and
        the key column cannot be ignored. An empty list clears the defaults.
        """
        with closing(self.connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            names = self._ignored(connection, dataset, ignore, defaults=False)
            connection.execute("UPDATE datasets SET ignored_columns_json = ? WHERE name = ?",
                               (json.dumps(names), dataset))
        return self.ignored_columns(dataset)

    def get_import(self, identifier: int) -> dict:
        """One import's details and quality counts."""
        with closing(self.connect()) as connection:
            return self._import(connection, identifier)

    def records(self, identifier: int, *, flagged=False, issues=None, columns=None, rules=None, limit=100,
                offset=0) -> list[dict]:
        """An import's records in source order, optionally only flagged ones, those with given issue codes, or
        those that broke given rules or rules in given columns (see `record_filter`)."""
        check_page(limit, offset)
        with closing(self.connect()) as connection:
            _, condition, params = self._record_filter(connection, identifier, flagged, issues, columns, rules)
            return [record_dict(row) for row in connection.execute(
                f"SELECT * FROM records WHERE import_id = ? {condition} ORDER BY number LIMIT ? OFFSET ?",
                (identifier, *params, limit, offset))]

    def record_export(self, identifier: int, *, flagged=False, issues=None, columns=None,
                      rules=None) -> tuple[list[str], int, Iterator[dict]]:
        """Every record `records` would list with these filters, for a CSV export, without pagination.

        Returns the import's headers, the most cells any listed record has (at least the header's width) and
        the records in source order. Inputs are checked before this returns; records are then read
        RECORD_BATCH at a time as the iterator is consumed, each batch on its own short connection.
        """
        with closing(self.connect()) as connection:
            headers, condition, params = self._record_filter(connection, identifier, flagged, issues, columns, rules)
            widest = connection.execute(
                f"SELECT MAX(json_array_length(raw_json)) FROM records WHERE import_id = ? {condition}",
                (identifier, *params)).fetchone()[0]

        def batches():
            after = 0
            while True:
                with closing(self.connect()) as connection:
                    rows = [record_dict(row) for row in connection.execute(
                        f"""SELECT * FROM records WHERE import_id = ? AND number > ? {condition}
                            ORDER BY number LIMIT ?""", (identifier, after, *params, RECORD_BATCH))]
                yield from rows
                if len(rows) < RECORD_BATCH:
                    return
                after = rows[-1]["number"]

        return headers, max(len(headers), widest or 0), batches()

    def _record_filter(self, connection, identifier, flagged, issues, columns, rules) -> tuple[list[str], str, list]:
        """The import's headers and the checked `record_filter` for its records, or NotFound."""
        issue_codes(issues or [])
        rule_names(rules or [])
        headers = self._import(connection, identifier)["headers"]
        condition, params = record_filter(flagged, issues, filter_columns(columns, headers), rules)
        return headers, condition, params

    def source(self, identifier: int) -> bytes:
        """The exact bytes that were imported."""
        with closing(self.connect()) as connection:
            row = connection.execute("SELECT source FROM imports WHERE id = ?", (identifier,)).fetchone()
            if row is None:
                raise NotFound(f"Import {identifier} does not exist.")
            return bytes(row["source"])

    def trace(self, dataset: str, key: str, limit=100, offset=0) -> list[dict]:
        """Every record with this exact normalized key across the dataset's versions, newest first."""
        check_page(limit, offset)
        with closing(self.connect()) as connection:
            self._dataset(connection, dataset)
            return [record_dict(row) for row in connection.execute(
                """SELECT r.*, i.version, i.source_name, i.sha256, i.imported_at FROM records r
                   JOIN imports i ON i.id = r.import_id JOIN datasets d ON d.id = i.dataset_id
                   WHERE d.name = ? AND r.entity_key = ? ORDER BY i.version DESC, r.number
                   LIMIT ? OFFSET ?""", (dataset, key, limit, offset)
            )]

    def history(self, dataset: str, key: str, limit=100, offset=0, ignore=None, defaults=True) -> dict:
        """How one exact normalized key's values changed across the dataset's clean versions, newest first.

        Flagged imports are not compared but are listed in `skipped_flagged` with the key's rows there, since
        a value that changed in a flagged import only shows up in the next clean one. Columns in `ignore` and,
        unless `defaults` is false, the dataset's saved defaults are left out, so a version where only they
        changed has no event.
        """
        check_page(limit, offset)
        if not isinstance(key, str) or not key:
            raise InvalidInput("Key must be a nonempty string.")
        with closing(self.connect()) as connection:
            ignored = self._ignored(connection, dataset, ignore, defaults)
            snapshots = [dict(row) for row in connection.execute(
                """SELECT i.id, i.version, i.source_name, i.sha256, i.imported_at, i.rejected_count
                   FROM imports i JOIN datasets d ON d.id = i.dataset_id WHERE d.name = ? ORDER BY i.version""",
                (dataset,)
            )]
            rows = [record_dict(row) for row in connection.execute(
                """SELECT r.* FROM records r JOIN imports i ON i.id = r.import_id JOIN datasets d ON d.id = i.dataset_id
                   WHERE d.name = ? AND r.entity_key = ? ORDER BY r.import_id, r.number""", (dataset, key)
            )]
        clean = [snapshot for snapshot in snapshots if not snapshot["rejected_count"]]
        records = {row["import_id"]: without(row, ignored) for row in rows if not row["issues"]}
        events = key_history(clean, records)[::-1]
        latest = None
        if clean and clean[-1]["id"] in records:
            record = records[clean[-1]["id"]]
            latest = {"version": clean[-1]["version"], "import_id": clean[-1]["id"], "record": record["number"],
                      "data": record["data"]}
        # The key's rows in each flagged import, which may be why its latest change is missing.
        skipped = [{"id": snapshot["id"], "version": snapshot["version"], "rejected_count": snapshot["rejected_count"],
                    "key_records": [{name: row[name] for name in ("number", "source_line", "issues")}
                                    for row in rows if row["import_id"] == snapshot["id"]]}
                   for snapshot in reversed(snapshots) if snapshot["rejected_count"]]
        return {"dataset": dataset, "key": key, "ignored": ignored, "clean_versions": len(clean),
                "present_in": sum(snapshot["id"] in records for snapshot in clean), "latest": latest,
                "skipped_flagged": skipped, "events": events[offset:offset + limit], "total_events": len(events),
                "limit": limit, "offset": offset}

    def select_versions(self, dataset: str, since=None, until=None) -> dict:
        """Pick two clean snapshots by version: the two newest by default, or `since`/`until`.

        Returns their IDs and versions and `skipped_flagged`, the flagged imports inside the compared range.
        """
        with closing(self.connect()) as connection:
            self._dataset(connection, dataset)
            return select_versions(connection, dataset, since, until)

    def latest_changes(self, dataset: str, limit=100, offset=0, kinds=None, since=None, until=None,
                       ignore=None, defaults=True) -> dict:
        """Diff the clean snapshots chosen by `select_versions`, adding their versions and `skipped_flagged`."""
        check_page(limit, offset)
        kinds = change_kinds(kinds)
        selected = self.select_versions(dataset, since, until)
        result = self.diff(selected["before_id"], selected["after_id"], limit, offset, kinds, ignore, defaults)
        return {"dataset": dataset, "before_version": selected["before_version"],
                "after_version": selected["after_version"], "skipped_flagged": selected["skipped_flagged"], **result}

    def diff(self, before_id: int, after_id: int, limit=100, offset=0, kinds=None, ignore=None,
             defaults=True) -> dict:
        """Compare two clean imports of one dataset by key, with full counts and a page of field-level changes.

        Columns in `ignore` are left out of the counts, the changes and the schema, together with the dataset's
        saved defaults unless `defaults` is false. Both imports must belong to that dataset.
        """
        check_page(limit, offset)
        kinds = change_kinds(kinds)
        before, after, ignored = self._comparable(before_id, after_id, ignore, defaults)
        result = compare(self._pairs(before_id, after_id, ignored), kinds, limit, offset)
        headers = [set(item["headers"]) - set(ignored) for item in (before, after)]
        return {"before_id": before_id, "after_id": after_id, "ignored": ignored, "counts": result["counts"],
                "schema": {"added": sorted(headers[1] - headers[0]), "removed": sorted(headers[0] - headers[1])},
                "kinds": kinds, "changes": result["changes"], "total_changes": result["total_changes"],
                "limit": limit, "offset": offset}

    def diff_changes(self, before_id: int, after_id: int, kinds=None, ignore=None, defaults=True) -> Iterator[dict]:
        """Every change of the requested kinds between two clean imports, in key order, without pagination.

        Inputs are checked before this returns. Records are read in batches as the result is consumed.
        """
        kinds = change_kinds(kinds)
        _, _, ignored = self._comparable(before_id, after_id, ignore, defaults)
        return iter_changes(self._pairs(before_id, after_id, ignored), kinds)

    def _comparable(self, before_id: int, after_id: int, ignore=None, defaults=True) -> tuple[dict, dict, list[str]]:
        """Two clean imports of one dataset and the checked columns to ignore, or a Conflict saying why they
        cannot be compared."""
        with closing(self.connect()) as connection:
            before = self._import(connection, before_id)
            after = self._import(connection, after_id)
            if before["dataset"] != after["dataset"]:
                raise Conflict("Compare imports from the same dataset.")
            if before["rejected_count"] or after["rejected_count"]:
                raise Conflict("Resolve flagged records and import a clean file before comparing snapshots.")
            ignored = self._ignored(connection, before["dataset"], ignore, defaults)
        return before, after, ignored

    def _pairs(self, before_id: int, after_id: int, ignored=()) -> Iterator[tuple]:
        """Both imports' clean records without ignored columns, paired by key in key order, as `merge_by_key`
        yields them."""
        return merge_by_key(self._clean_records(before_id, ignored), self._clean_records(after_id, ignored))

    def _clean_records(self, identifier: int, ignored=()) -> Iterator[tuple[str, dict]]:
        """An import's clean records as (key, record) in key order, read RECORD_BATCH rows at a time.

        Each batch uses its own short connection, so a slow reader holds no lock between batches and the
        iterator can be resumed from another thread. Imports never change, so batches cannot drift.
        """
        after = ""
        while True:
            with closing(self.connect()) as connection:
                rows = connection.execute(
                    """SELECT number, entity_key, data_json FROM records
                       WHERE import_id = ? AND issue_count = 0 AND entity_key > ? ORDER BY entity_key LIMIT ?""",
                    (identifier, after, RECORD_BATCH)).fetchall()
            for row in rows:
                yield row["entity_key"], without({"number": row["number"], "data": json.loads(row["data_json"])},
                                                 ignored)
            if len(rows) < RECORD_BATCH:
                return
            after = rows[-1]["entity_key"]
