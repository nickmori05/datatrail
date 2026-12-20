# Datatrail

[![CI](https://github.com/nickmori05/datatrail/actions/workflows/tests.yml/badge.svg)](https://github.com/nickmori05/datatrail/actions/workflows/tests.yml)

Datatrail is a small backend for investigating what changed between CSV
exports of the same dataset. Each import is saved as a versioned snapshot with
its exact original bytes and a row-level quality report. Rows with duplicate,
missing or malformed keys, wrong column counts, empty required cells or values
that fail declared column types, allowed values, patterns or ranges are kept and
labelled instead of being dropped, and snapshots with flagged rows are never
used for comparisons. Clean snapshots can be compared field by field, and any
key can be traced back through every version to its source file and line, or
read as a history of when its values changed. A dataset summary shows, version
by version, how many rows were flagged and why, and how many keys changed.
Columns that change on every export, such as sync timestamps, can be left out
of any comparison so they do not drown out real changes.
It runs as a command-line tool (standard library only) or a FastAPI service,
both backed by one SQLite file.

## Quick start

Requires Python 3.11 or later and nothing else:

```sh
git clone https://github.com/nickmori05/datatrail.git
cd datatrail
python3 scripts/demo.py
```

The demo imports the fictional files in `examples/` into a temporary database
and prints the results as JSON. Two supplier exports differ by one moved, one
removed and one added supplier. A third, messy export is flagged and left out
of the comparison. An invoice file has an amount and a due date that fail
their column types and a negative amount below its minimum, and a contacts file
has a missing email, a malformed supplier ID and an unexpected region. A parts
file separated by semicolons, as many European spreadsheet exports are, keeps
the commas in its prices and descriptions.

## Usage

### Command line

```sh
python3 -m datatrail import suppliers examples/suppliers-before.csv --key supplier_id
python3 -m datatrail import suppliers examples/suppliers-after.csv --key supplier_id
python3 -m datatrail datasets
python3 -m datatrail imports suppliers
python3 -m datatrail verify suppliers
python3 -m datatrail show 1
python3 -m datatrail diff 1 2
python3 -m datatrail changes suppliers
python3 -m datatrail changes suppliers --since 1
python3 -m datatrail changes suppliers --until 2
python3 -m datatrail changes suppliers --ignore city
python3 -m datatrail ignored suppliers --ignore city
python3 -m datatrail changes suppliers --format csv > changes.csv
python3 -m datatrail changes suppliers --format csv --spreadsheet > changes-for-excel.csv
python3 -m datatrail trace suppliers S002
python3 -m datatrail history suppliers S002
python3 -m datatrail import suppliers examples/suppliers-messy.csv --key supplier_id
python3 -m datatrail records 3 --flagged
python3 -m datatrail records 3 --issue duplicate_key
python3 -m datatrail records 3 --flagged --format csv > flagged.csv
python3 -m datatrail summary suppliers
python3 -m datatrail import invoices examples/invoices.csv --key invoice_id \
  --type amount:decimal --type due_date:date --min amount:0
python3 -m datatrail records 4 --issue invalid_value
python3 -m datatrail import contacts examples/contacts.csv --key contact_id \
  --required email --allow region:east --allow region:west \
  --pattern 'supplier_id:S[0-9]{3}'
python3 -m datatrail records 5 --flagged
python3 -m datatrail records 5 --column region
python3 -m datatrail import parts examples/parts-eu.csv --key sku --delimiter semicolon
```

The IDs above assume a fresh database; use the IDs your imports return. Every
command prints JSON. `python3 -m datatrail COMMAND --help` lists the options.

The database is `.local/datatrail.sqlite3` in the working directory, which Git
ignores. Set `DATATRAIL_DB`, or put `--database PATH` before the command, to use
another file.

Exit codes: `0` success, `1` an import was saved with flagged rows or `verify`
found a problem, `2` invalid input, a missing resource, a conflict or a storage error, `130` interrupted.

### HTTP API

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m uvicorn datatrail.api:app --host 127.0.0.1 --port 8000
```

In another terminal:

```sh
curl -i -X POST 'http://127.0.0.1:8000/datasets/suppliers/imports?key=supplier_id&source_name=before.csv' \
  -H 'Content-Type: text/csv' --data-binary @examples/suppliers-before.csv
curl 'http://127.0.0.1:8000/datasets/suppliers/trace?key=S002'
```

Interactive docs are at `http://127.0.0.1:8000/docs`. The API reads the same
`DATATRAIL_DB` setting as the CLI, so both see the same data.

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/datasets/{name}/imports?key=column&source_name=file.csv` | Upload raw CSV bytes |
| POST | `/datasets/{name}/imports?key=column&delimiter=semicolon` | Upload a file separated by semicolons, tabs or pipes |
| POST | `/datasets/{name}/imports?key=column&type=amount:decimal` | Upload with column type checks |
| POST | `/datasets/{name}/imports?key=column&required=email&allow=region:east` | Upload with value rules |
| POST | `/datasets/{name}/imports?key=column&type=amount:decimal&min=amount:0` | Upload with a typed range |
| GET | `/datasets` | List datasets |
| GET | `/datasets/{name}/ignored` | Show a dataset's saved default ignored columns |
| POST | `/datasets/{name}/ignored?ignore=synced_at` | Replace a dataset's saved default ignored columns |
| GET | `/datasets/{name}/imports` | List snapshots, newest first |
| GET | `/datasets/{name}/summary` | Quality and change counts for each version, newest first |
| GET | `/datasets/{name}/verify` | Check each import's saved data against its original bytes |
| GET | `/imports/{id}` | Import metadata and quality counts |
| GET | `/imports/{id}/records?flagged=true` | Inspect flagged rows |
| GET | `/imports/{id}/records?issue=invalid_value` | Inspect rows with one kind of issue |
| GET | `/imports/{id}/records?column=email&rule=required` | Inspect rows that broke a rule, or a rule in one column |
| GET | `/imports/{id}/records?flagged=true&format=csv` | Download every flagged row with its issues and original cells as CSV |
| GET | `/imports/{id}/source` | Download the exact original bytes |
| GET | `/datasets/{name}/trace?key=value` | Trace one normalized key |
| GET | `/datasets/{name}/history?key=value` | Show when one key was added, changed or removed |
| GET | `/diff?before=1&after=2&kind=changed` | Compare two clean snapshots |
| GET | `/datasets/{name}/changes?kind=added` | Compare the two newest clean snapshots |
| GET | `/datasets/{name}/changes?since=1` | Compare a baseline version with the newest clean snapshot |
| GET | `/datasets/{name}/changes?until=2` | Compare an end version with the newest clean snapshot before it |
| GET | `/datasets/{name}/changes?ignore=synced_at` | Compare without a column; also on `/diff`, `history` and `summary` |
| GET | `/datasets/{name}/changes?defaults=false` | Compare every column, skipping saved default ignored columns |
| GET | `/diff?before=1&after=2&format=csv` | Download every change between two clean snapshots as CSV |
| GET | `/datasets/{name}/changes?format=csv` | Download every change between chosen versions as CSV |
| GET | `/datasets/{name}/changes?format=csv&spreadsheet=true` | Download the same CSV prepared for a spreadsheet |
| GET | `/health/live` | Check that the API is responding |
| GET | `/health/ready` | Check that the import table is readable |

Uploads return `201`, or `200` for an exact retry of bytes already stored for
that dataset, with a `Location` header for the import. The retry is not parsed
again. An import with flagged rows is still saved; check `rejected_count` and
`issue_counts` in the response. Lists and diffs accept `limit` and `offset`.

| Status | Meaning |
| --- | --- |
| `400` | Invalid CSV, column types, value rules or ranges, an unknown or key column in `ignore` or saved ignored columns, or a record filter naming a column the import does not have |
| `404` | Missing dataset, import or version |
| `409` | Changed key column, column types or value rules, or a comparison involving flagged snapshots |
| `413` | Upload larger than 5 MiB, checked while streaming even without a reliable Content-Length |
| `415` | Body is not `Content-Type: text/csv` |
| `422` | Invalid query parameters, including `limit` or `offset` on a CSV export, or `spreadsheet` on JSON |
| `503` | Storage unavailable |

The API never fetches remote URLs or opens server file paths supplied by
clients. Readiness does not prove writes will succeed.

### Docker

```sh
docker compose up --build -d --wait
curl http://127.0.0.1:8000/health/ready
docker compose exec api python -m datatrail datasets
docker compose down
```

The API listens on localhost port 8000; set `DATATRAIL_PORT=8001` if that port
is taken. The container runs as a non-root user with a read-only root
filesystem. Data lives in the `datatrail-data` volume, which survives
`docker compose down` and is deleted by `docker compose down --volumes`. The CLI
inside the container shares the API's database, which is separate from your
local one.

## Import rules

- UTF-8 CSV with an optional BOM and standard quoting, separated by commas
  unless the import names another delimiter (below).
- At most 5 MiB, 50,000 data records and 64 columns. Column names must be
  nonempty, unique after trimming and at most 128 characters. Very large fields
  also hit Python's CSV field size limit.
- Header and cell whitespace is trimmed for comparison; the original bytes and
  cells are kept. Values stay strings, so `001` and `1` are different keys, and
  matching is case-sensitive.
- Each dataset has one key column, fixed when the dataset is created.
- Structurally invalid CSV, a bad encoding, an exceeded limit, or a missing key
  column or column with a type or value rule rejects the whole file and saves
  nothing.
- Row-level problems are saved with the raw cells and one or more issue codes:

  | Code | Meaning |
  | --- | --- |
  | `column_count` | The row has more or fewer cells than the header |
  | `missing_key` | The key cell is empty |
  | `duplicate_key` | The key appears more than once; every occurrence is flagged, none is picked as the winner |
  | `invalid_value` | A cell does not match its column type, allowed values or pattern |
  | `missing_value` | A required cell is empty |

- Blank lines are skipped. A header-only file is a valid empty snapshot.
- Importing identical bytes into the same dataset again returns the original
  import with `replayed: true`, keeping its first source name and timestamp.
  That is decided from the saved hash before the file is parsed again, so a
  retry does not re-check every cell and does not wait for an import that is
  already writing. It still has to name the same key column, column types and
  value rules; a different set is a conflict. Any other change to the bytes,
  even whitespace, creates a new version. Versions follow import order, not
  dates inside the files.

### Delimiters

`import --delimiter NAME` (`delimiter=` in the API) reads a file whose fields
are separated by something other than commas. `comma` is the default; the
others are `semicolon`, `tab` and `pipe`. Names are used instead of characters
because `;` and tabs are awkward to pass in a shell or a URL.

- The delimiter belongs to the file, not the dataset, so a supplier can switch
  from commas to semicolons between exports. Values are compared after
  parsing, so the switch alone changes no keys in `diff`, `changes` or
  `history`. `show`, `imports` and import responses include `delimiter`, and
  older imports show `comma`.
- Quoting is the same for every delimiter: a field containing the delimiter, a
  quote or a line break is wrapped in double quotes. Other separators need no
  quoting, so `Hex bolts, M8` is one field in a semicolon file.
- There is no automatic detection, since a wrong guess would split every row
  differently and still look valid. When the key column is missing because the
  whole header was read as one column, the error names the delimiters that
  header contains, for example "set the delimiter to semicolon".
- Importing the same bytes with a different delimiter is a conflict (`409`)
  rather than a retry, since they would be split into different records.
- CSV exports are always comma-separated, whatever the imports used, and
  `/imports/{id}/source` returns the original bytes as they were. A decimal
  comma such as `0,42` is still text; the `decimal` type only accepts a
  decimal point.

## Column types

`import --type COLUMN:TYPE` (repeatable; `type=` in the API) declares that a
column holds one kind of value. Rows with a value that does not match are
flagged with `invalid_value`.

| Type | Accepts | Rejects |
| --- | --- | --- |
| `integer` | `42`, `-7`, `+003` | `4.0`, `1e3`, `1,000` |
| `decimal` | `9.50`, `-.5`, `12.` | `9.5.1`, `1e3`, `$9`, `1,000` |
| `date` | Calendar-valid ISO dates such as `2026-02-28` | `2026-02-30`, `02/28/2026`, `2026-2-28` |

Checks use the trimmed value and ASCII digits only. Empty cells are not
checked, so a type does not make a column required. Key columns can be typed.
`records` lists each row's failing columns in `invalid_columns`.

Types are saved with the dataset when it is created, like the key column. Later
imports can leave out `--type` and are still checked against the saved types, or
repeat the same set. A different set is a conflict, so every version of a
dataset is checked by the same rules. `datasets`, `show` and import responses
include `column_types`. Databases created before column types existed are
upgraded in place on startup; their datasets have no types.

## Value rules

Value rules check what a column may contain beyond its type. Each is
repeatable on `import` and in the upload query string:

| CLI | API | Flags a row when |
| --- | --- | --- |
| `--required COLUMN` | `required=COLUMN` | The cell is empty (`missing_value`) |
| `--allow COLUMN:VALUE` | `allow=COLUMN:VALUE` | The cell is not one of the column's allowed values (`invalid_value`) |
| `--pattern COLUMN:PATTERN` | `pattern=COLUMN:PATTERN` | The cell does not fully match the regular expression (`invalid_value`) |
| `--min COLUMN:VALUE` | `min=COLUMN:VALUE` | The typed cell is less than `VALUE` (`invalid_value`) |
| `--max COLUMN:VALUE` | `max=COLUMN:VALUE` | The typed cell is greater than `VALUE` (`invalid_value`) |

- Each `--allow` adds one accepted value, so values may contain commas.
  Everything after the first colon is the value or pattern, so those may
  contain colons, but a column named in a value rule cannot. A column can have
  up to 1,000 allowed values and one pattern of at most 256 characters.
- Columns, values and patterns are trimmed, since cells are trimmed before they
  are checked. Matching is exact and case-sensitive; use `(?i)` in a pattern to
  ignore case. Patterns use Python's `re` syntax and must match the whole value,
  so `S[0-9]{3}` accepts `S001` but not `S0011`. An invalid pattern is a `400`,
  as is one that nests repetition, such as `(a+)+` or `(a|aa)+`. That shape
  makes Python try every way to split a value and can hold up the import.
  Repeating a single piece is fine, including an optional tail such as
  `[0-9]+(\.[0-9]+)?`, and so is a small bounded nest such as
  `(\d{1,3}\.){3}\d{1,3}`. A backreference is rejected too.
- `--min` and `--max` set inclusive bounds on a column with an `integer`,
  `decimal` or `date` type, declared on the same import or saved with the
  dataset. Numbers compare by value, so `9.50` is below `10`, and dates compare
  as calendar dates. A bound must be a valid value of the column's type (an
  integer column takes `--min qty:1`, not `--min qty:1.5`), each column has at
  most one of each, and a minimum cannot be above its maximum. Bounds are saved
  in one spelling, so `0`, `+0` and `0.00` are the same rule and are shown as
  `0`.
- A value that fails its column type is reported as `type` only; ranges are
  checked for values the type accepts.
- Like types, allowed values, patterns and ranges only check nonempty cells. Add
  `--required` to also reject empty ones. The key column is always required, so
  naming it in `--required` is an error.
- Rules combine with each other and with types. `records` lists each flagged
  row's failing columns in `invalid_columns` and the rules each one broke in
  `failed_rules`, for example `{"qty": ["type"], "region": ["allowed"],
  "amount": ["min"]}`.

Value rules are saved with the dataset on its first import and work like column
types: later imports can leave them all out, or repeat the same set in any
order. Changing, adding or dropping a rule is a conflict. `datasets`, `show` and
import responses include `rules`, with `minimum` and `maximum` mapping each
bounded column to its bound. Databases created before value rules existed
are upgraded in place on startup: their datasets have no rules, and rows that
failed a column type list `{"COLUMN": ["type"]}` in `failed_rules`. Datasets
saved before ranges existed have no bounds.

## Investigating changes

- `summary DATASET` shows a dataset's settings and how it developed, one entry
  per version, newest first. The top level has the key column, `column_types`,
  `rules`, `import_count`, `clean_versions`, `flagged_versions`,
  `latest_version` and `latest_clean_version` (`null` when every version is
  flagged). Each version has its import ID, source name, SHA-256, timestamp and
  record counts, plus:

  | Field | Value |
  | --- | --- |
  | `clean` | Whether the version can be compared |
  | `issue_counts` | Rows carrying each issue code, as in `show` |
  | `invalid_columns` | Rows failing a type or value rule in each column, for example `{"email": 2}` |
  | `schema` | Columns `added` and `removed` since `previous_version`, flagged or not; `null` for version 1 |
  | `changes` | `added`, `removed`, `changed` and `unchanged` key counts against `compared_with`, the clean version before it; `null` for flagged versions and the first clean one |

  `changes` counts the same way as `diff`, so a version that only reorders
  columns has no changed keys. Flagged versions are skipped, as they are by
  `changes`. The top level also includes `ignored_columns`, the dataset's saved
  defaults, and `ignored`, the columns left out of this summary. It accepts
  `--limit` and `--offset`; a version on one page is still compared with an
  older clean version on another.
- `show ID` prints one import's source name, SHA-256, timestamp, columns, column
  types, record counts and `issue_counts`: how many rows carry each issue code,
  with zeros for codes that did not occur. It never prints the file contents.
- `records ID` shows raw cells, normalized values, issue codes, record numbers
  and the starting line of each record, including after multiline fields.
  Rows that break a type or value rule list the failing columns and rules in
  `invalid_columns` and `failed_rules`.
  `--flagged` lists only flagged rows, and `--issue CODE` (repeatable) only rows
  with any of those codes. `--format csv` writes every listed row as CSV; see
  [Flagged record exports](#flagged-record-exports).
  `--column COLUMN` and `--rule RULE` (both repeatable; `column=` and `rule=` in
  the API) narrow the list to rows that broke a type or value rule.
  `--column region` lists rows that broke any rule in `region`,
  `--rule required` rows with an empty required cell in any column, and both
  together rows that broke one of the rules in one of the columns, so
  `--column qty --rule allowed` skips a row whose `qty` only failed its type.
  Rules are `type`, `required`, `allowed` and `pattern`, the names
  `failed_rules` uses. A column that is not in the import's header is an error
  rather than an empty list, since it is almost always a typo. This is the
  drill-down for the summary's `invalid_columns`: when it shows
  `{"email": 2}`, `records ID --column email` lists those two rows. Duplicate
  keys, missing keys and wrong column counts break no value rule, so these
  filters leave them out; use `--issue` for those.
- `trace DATASET KEY` finds an exact normalized key in every version, newest
  first, including flagged duplicates.
- `history DATASET KEY` turns the same exact key into a timeline of the clean
  versions where it was `added`, `changed` or `removed`, newest first. Each event
  has the changed fields with before and after values, `previous_version` (the
  clean version it was compared with), the record numbers and source lines on
  both sides, and the import's source name, SHA-256 and timestamp. Versions
  where nothing changed are left out; `present_in` counts the clean versions
  that contain the key, and `latest` is its record in the newest clean snapshot,
  or `null` if it is not there. Flagged imports are not compared. They are
  listed in `skipped_flagged` with the key's rows and issue codes in each, so a
  change hidden by a broken export is visible. An unknown key has an empty
  history rather than a `404`.
- `diff BEFORE AFTER` compares two clean imports of the same dataset by key. It
  reports added, removed, changed and unchanged counts, field-level before and
  after values with the original record numbers, and added or removed columns.
  A missing field is `null`; an empty one is `""`. Column and row order do not
  matter. `--kind added|removed|changed` (repeatable) lists only those changes;
  the counts still cover every key. Both imports are read from SQLite in key
  order, 1,000 records at a time, so a comparison holds at most a batch from
  each side and the requested page, however large the snapshots are.
- `changes DATASET` runs the same comparison by version instead of import ID.
  By default it compares the two newest clean snapshots. `--since VERSION` picks
  the older side and `--until VERSION` the newer side; with only one of them, the
  other side is the nearest clean snapshot. The result lists `skipped_flagged`,
  the flagged imports inside the compared range, so a broken latest export is
  not mistaken for "nothing changed". An unknown version is not found (`404`),
  a flagged version or a missing clean counterpart is a conflict (`409`), and a
  `--since` that is not older than `--until` is invalid (`400`).

Lists accept `--limit` (1–1,000, default 100) and `--offset`. Filters apply
before pagination, and an empty page means there are no more results.

### Ignoring columns

Some exports rewrite a column on every run: a `synced_at` timestamp, an export
batch number, an ETag. Every key then shows up as changed, and the real changes
are lost among them. `--ignore COLUMN` (repeatable; `ignore=` in the API) on
`diff`, `changes`, `history` and `summary` compares as if neither snapshot had
that column:

- A key whose only differences are in ignored columns counts as `unchanged`,
  and `history` has no event for a version where only they changed.
- Ignored columns are left out of `fields`, CSV export rows, `schema` (so
  adding or dropping one is not a schema change) and `history`'s `latest`
  record. Added and removed keys list their other fields.
- Results include `ignored`, the trimmed, sorted and deduplicated columns, so
  a saved result says what it left out.
- Each column must appear in at least one version of the dataset, so a typo is
  an error (`400`, exit 2) rather than silently ignoring nothing. The key column
  cannot be ignored.
- A dataset can save default ignored columns with `ignored DATASET --ignore COLUMN`
  (repeatable; `POST /datasets/{name}/ignored?ignore=COLUMN`). `ignored DATASET`
  (`GET /datasets/{name}/ignored`) shows the saved list. `--clear` or a POST with
  no `ignore` parameters saves an empty list. Names are checked like a
  comparison's `--ignore`: each must appear in some version, and the key column
  cannot be ignored. Unlike the key column, types and value rules, the saved
  list can be replaced later. `datasets`, `show`, import responses and `summary`
  include `ignored_columns`. Databases created before saved ignored columns
  existed are upgraded in place on startup; their datasets start with none.
- `diff`, `changes`, `history` and `summary` apply those saved defaults
  automatically. Per-request `--ignore` (`ignore=` in the API) is merged with
  them, so `--ignore city` still leaves out a saved `synced_at`. `--no-defaults`
  (`defaults=false` in the API) skips the saved list and uses only the columns
  named on that request. Results still include `ignored`, the columns actually
  left out. `diff` uses the defaults of the dataset both imports belong to.
- Saving or applying ignored columns changes no imported records. Imports,
  quality checks, `trace`, `records` and `issue_counts` still see every column,
  so ignoring a column never unflags a row that broke a rule in it.

## CSV exports

`diff` and `changes` accept `--format csv` (`format=csv` in the API) to write
every listed change as CSV instead of one page of JSON, for a spreadsheet or
another tool. There is one row per changed field:

| Column | Value |
| --- | --- |
| `key` | The normalized key |
| `kind` | `added`, `removed` or `changed` |
| `field` | The column name |
| `before`, `after` | The trimmed values on each side |
| `before_record`, `after_record` | Record numbers in each import |

An added key has a row for each of its fields with an empty `before`, and a
removed key the reverse. Rows follow key order, then field name. `--kind`
filters rows as it does for JSON. Exports are never paginated, so `--limit` or
`--offset` with `--format csv` is an error (`422` in the API).

The CSV has a header row, UTF-8 text without a byte order mark, standard quoting
and CRLF line endings. The CLI writes it as UTF-8 bytes even when the terminal
uses another encoding. It has no counts or schema summary; use JSON for those. A
missing field and an empty value are both written as an empty cell; JSON keeps
them apart (`null` versus `""`). Records are read in the same batches as `diff`
while the file is written, so memory stays flat for any snapshot size. Each
batch is a separate short query, so a slow download does not hold a database
lock that would make imports wait. For `changes`, the CLI prints the compared
versions and any skipped flagged versions to stderr, and the API sends them as
`X-Datatrail-Before-Version`, `X-Datatrail-After-Version` and
`X-Datatrail-Skipped-Flagged` (comma-separated, empty when none). API downloads
are streamed as attachments named `diff-1-2.csv` or `suppliers-v1-v2.csv`.

Values are written exactly as imported. That suits other tools, but not
opening the file directly in a spreadsheet: Excel, LibreOffice and Google Sheets
evaluate a cell that starts with `=`, `+`, `-` or `@` as a formula, which a
hostile source file can use to fetch URLs or show misleading results.

### Spreadsheet exports

Add `--spreadsheet` (`spreadsheet=true` in the API) to a CSV export that a
person will open in a spreadsheet program:

- Text in the `key`, `field`, `before` and `after` columns that starts with `=`,
  `+`, `-`, `@`, a tab or a line break gets a leading apostrophe, so
  `=HYPERLINK(...)` arrives as the text `'=HYPERLINK(...)` instead of a formula.
- Plain numbers such as `-5`, `+003` or `-.5` are left alone: a number cannot
  call a function or fetch anything, and escaping it would turn every negative
  amount into text. `-1e3` and `+1,000` are not plain numbers and are escaped.
- The file starts with a UTF-8 byte order mark, so Excel shows accented and
  non-Latin text correctly instead of guessing a legacy encoding.

Everything else (columns, row order, `--kind`, headers, filenames and errors)
matches a plain CSV export. `--spreadsheet` without `--format csv` is an error
(`422` in the API). The escaping changes values, so use plain CSV for anything
that reads the file programmatically. An escaped value cannot be told apart
from an imported value that already started with an apostrophe.

### Flagged record exports

`records ID --format csv` (`format=csv` on `/imports/{id}/records`) writes every
row that `records` would list, with the same `--flagged` and `--issue` filters
(`flagged=` and `issue=` in the API), as one CSV file. It is meant for
sending a broken export back to whoever produced it: each row says what is
wrong and shows the cells exactly as they were in the file.

| Column | Value |
| --- | --- |
| `record`, `line` | The record number and the line it starts on in the source file |
| `issues` | Issue codes separated by spaces, for example `duplicate_key invalid_value` |
| `failed_rules` | The columns that broke a type or value rule and the rules each broke, as compact JSON such as `{"email":["required"]}`; empty when none did |
| The import's columns | The original, untrimmed cells, under the file's own header |

A row with more cells than the header (`column_count`) keeps its extra cells in
trailing columns with blank names, and a row with fewer is padded with empty
cells, so every row has the same width. Rows follow source order. Header row,
encoding, line endings and the ban on `--limit` and `--offset` are as for change
exports. `--spreadsheet` escapes formula-like original cells and column names
the same way, which matters most here: these are exactly the rows nobody has
checked yet. Rows are read from SQLite 1,000 at a time while the file is
written. API downloads are named `import-3-records.csv`. If the file has its own `record`, `line`, `issues` or
`failed_rules` column, both appear under that name; use column positions.

## Design

| Module | Responsibility |
| --- | --- |
| `datatrail/ingest.py` | Parse CSV bytes and assign issue codes, before any write |
| `datatrail/rules.py` | Column types, value rules and ranges, and the cells each one accepts |
| `datatrail/patterns.py` | Rejecting value-rule patterns whose repetition can stall an import |
| `datatrail/store.py` | SQLite schema setup, imports and queries |
| `datatrail/versions.py` | Choosing the clean snapshots that `changes` compares by version |
| `datatrail/verify.py` | Checking saved imports against their source bytes and a fresh parse |
| `datatrail/summary.py` | Per-version quality and key change counts, computed in SQLite |
| `datatrail/compare.py` | Key-by-key comparison of two snapshots' records, read in key order, minus ignored columns |
| `datatrail/export.py` | CSV rows for a comparison or flagged records, written in bounded chunks, optionally escaped for spreadsheets |
| `datatrail/__main__.py` | Command-line interface |
| `datatrail/api.py` | FastAPI app and HTTP error mapping |

A file that is not already stored is parsed and classified first. The dataset,
the import, the original file and all records are then written in one SQLite
transaction, so a failure leaves nothing behind. An exact retry is answered
from the saved hash before that parse, and it does not take the write lock.
`BEGIN IMMEDIATE` and uniqueness constraints stop two new imports of the same
bytes from creating duplicate versions. Identity comes only from the key
column; similar keys are never merged.

There are no edit or delete operations. Hashes identify imported bytes but do
not authenticate their source, and anyone with direct access to the database
file can change it. `verify` detects such changes; it cannot prevent them.

## Verifying imports

Every finding Datatrail reports comes from the records it saved at import time,
not from rereading the files. `verify DATASET` checks that those records still
match the original bytes kept with each import, for example after restoring a
backup, copying the database between machines, or editing it with another
SQLite tool. For each import, newest first, it:

- recomputes the SHA-256 of the stored source and compares it with the saved one;
- parses the source again with the dataset's key column, column types and value
  rules, which cannot change, and compares the header, the record counts and
  every record (line, key, raw cells, trimmed values, issue codes and failed
  rules) with what was saved.

Each import has `verified` and a list of `problems`, empty when it matches. A
problem has a `check` (`sha256`, `parse`, `headers`, `counts` or `records`) and
a `detail` message. `counts` lists each saved count next to the source's, and
`records` gives how many records differ (`count`) and the first ten record
numbers, including records missing from the database or added to it. The top
level has `checked` and `failed`, the number of imports on the page that did not
verify. The CLI exits with `1` when `failed` is not zero; the API returns `200`
either way, so check `failed`. `--limit` and `--offset` page through the
imports as for other lists.

Flagged imports are checked like clean ones, since their quality report is
saved data too. Imports from databases created before column types or value
rules existed verify as long as they were not changed. Each source is read and
parsed on its own, and records are read 1,000 at a time on separate short
queries, so memory stays at what one import needs and imports are not held up.
A check reparses every file, so it takes about as long as importing them did:
about 0.3 s for a 50,000-record import with ten columns.
Verification only reports differences; it does not repair them, and someone who
can edit the database can also rewrite the source, the hash and the records
together so that they agree.

## Development

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/ruff check .
```

Tests use temporary databases and synthetic fixtures. They cover parsing edge
cases, duplicate handling, value rules and ranges, source preservation, atomic rollback,
concurrent retries and version allocation, schema upgrades, key history,
dataset summaries (including randomized checks that their change counts match
`diff`, with and without ignored columns), saved default ignored columns,
batched comparisons (randomized
checks against a whole-snapshot comparison, key order for non-ASCII keys, flat
memory and no lock held between batches), pagination, CLI and API error paths,
formula escaping, flagged record exports, record filters by column and rule
(checked against a reference for every combination), and the demo.

With Docker and Compose available, `python3 scripts/docker_smoke.py` builds the
image and runs the API in its own Compose project, volume and random localhost
port. It checks uploads, retries, quality, type, value rule and range checks,
record filters by column and rule, diffs, version lookups, ignored columns, key
history, dataset summaries, plain and spreadsheet CSV exports, a 30,000-record
CSV export, a flagged record export, source downloads, CLI and API sharing one
database, and persistence across container recreation, then removes everything
it created.

GitHub Actions runs ruff, the test suite on Python 3.11 and 3.14, and the Docker
check.

## Limitations

- Built for one trusted local workspace: no authentication, users or
  per-user isolation. Keep the API bound to localhost.
- Snapshots are bounded (5 MiB, 50,000 records). Comparisons and exports read
  records in batches, but an import still parses the whole file in memory before
  writing it; a 50,000-record file with ten columns took the process to about
  120 MiB. A JSON `diff` still reads every record to count changes, even for a
  small page. There is no background queue, retention policy or migration
  framework beyond the additive upgrade on startup.
- CSV exports cannot tell a missing field from an empty one. Formula escaping
  is opt-in and covers the leading characters spreadsheets commonly treat as
  formulas; other programs may have rules of their own.
- Keys are matched exactly. There is no fuzzy matching, cross-source entity
  resolution or automatic type inference. A renamed key appears in `history`
  as one key removed and another added.
- `history` only sees clean versions, so a value that changed and changed back
  inside flagged imports leaves no event; check `skipped_flagged`.
- Column types cover integers, decimals and ISO dates only. Ranges are fixed
  bounds; there are no relative dates such as "not in the future",
  cross-column checks (a due date after an issue date) or locale-specific
  number formats.
  A dataset's key column, types and value rules cannot change; use a new dataset
  name.
- Patterns run with Python's `re`. New patterns that nest repetition are
  rejected, as described under value rules. There is still no time limit on a
  pattern that was accepted, including one saved before that check, so a
  dataset that already has one keeps running it on each new file. An exact
  retry of bytes already stored does not run it again. Rules cannot be edited,
  so the way off such a pattern is a new dataset.
- Versions reflect import order, not dates inside the files.
- `summary` recomputes every count on each request. Change counts run in SQLite
  without loading snapshots into Python, at roughly 15 ms per version for
  10,000-record snapshots and 45 ms for 50,000, and up to about 0.15 s and 0.5 s
  when the column order changes. A full page of 100 large versions can therefore
  take from several seconds to most of a minute; use a smaller `--limit`. It
  counts changes but does not list them; use `changes --until VERSION` for that.
  With `--ignore`, a version where every record differs only in an ignored
  column takes about 0.13 s, since each record is then compared field by field.
- Ignored columns are matched by exact name, so a column renamed between
  exports has to be listed under both names, including in a dataset's saved
  defaults.
