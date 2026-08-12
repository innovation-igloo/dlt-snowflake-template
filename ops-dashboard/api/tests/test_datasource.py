"""Row shaping in datasource._normalize.

These cover the seam between the two data modes. Fixture mode reads JSON that already
uses API field names, live mode reads Snowflake columns, and _normalize is the only
place the two are reconciled. A mismatch here raises KeyError against a real account
while every fixture test still passes, so it is worth pinning directly.
"""

from app import datasource


def test_normalize_renames_target_database_to_target() -> None:
    # db.query lowercases column names but does not rename them, so a live row arrives
    # as target_database. Consumers all read row["target"].
    row = datasource._normalize({"target_database": "DLT", "pipeline": "sample"})
    assert row["target"] == "DLT"
    assert "target_database" not in row


def test_normalize_leaves_an_already_normalized_row_alone() -> None:
    # Fixture rows already carry `target`. Normalizing one must not blank it out.
    row = datasource._normalize({"target": "DLT", "pipeline": "sample"})
    assert row["target"] == "DLT"


def test_normalize_passes_absent_variant_and_timestamp_columns_through_as_none() -> None:
    # A row missing these keys still comes back with them present, so consumers can use
    # .get() or a truthiness check without a KeyError. None rather than {} is deliberate:
    # db.parse_variant passes None through, which distinguishes "no data recorded" from
    # "recorded an empty object".
    row = datasource._normalize({"target_database": "DLT"})
    assert row["row_counts"] is None
    assert row["resources"] is None
    assert row["run_started_at"] is None
    assert row["run_ended_at"] is None


def test_normalize_parses_a_variant_json_string() -> None:
    # VARIANT columns arrive from the connector as JSON text, not as dicts.
    row = datasource._normalize({"target_database": "DLT", "row_counts": '{"customers": 42}'})
    assert row["row_counts"] == {"customers": 42}
