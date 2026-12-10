"""nb_silver's SILVER_SCHEMA is hand-written; this is what stops it drifting.

The same duplicate-and-test pattern as bronze and silver on the other two
platforms: the schema stays readable in the notebook, and a generator that
grows, renames or retypes a column fails here instead of in Fabric.
"""

from __future__ import annotations

import datetime as dt
import decimal
import types
import typing

import pytest

from intus_fabric.notebooks import silver_schema
from intus_gen.domains import all_datasets

SCHEMA = silver_schema()
DATASETS = {dataset.name: dataset for dataset in all_datasets()}


def _spark_family(python_type: object) -> str:
    """The Spark type family a record field's annotation must map to."""
    if isinstance(python_type, types.UnionType) or typing.get_origin(python_type) is typing.Union:
        (inner,) = [arg for arg in typing.get_args(python_type) if arg is not type(None)]
        return _spark_family(inner)
    return {
        str: "string",
        bool: "boolean",
        int: "bigint",
        float: "decimal",
        decimal.Decimal: "decimal",
        dt.date: "date",
        dt.datetime: "timestamp",
    }[python_type]


def test_silver_covers_exactly_the_generated_datasets():
    assert set(SCHEMA) == set(DATASETS)


@pytest.mark.parametrize("name", sorted(DATASETS))
def test_columns_match_the_generator_in_order(name):
    assert [column for column, _ in SCHEMA[name]] == list(DATASETS[name].header())


@pytest.mark.parametrize("name", sorted(DATASETS))
def test_types_match_the_record_annotations(name):
    hints = typing.get_type_hints(DATASETS[name].record)
    for column, spark_type in SCHEMA[name]:
        family = spark_type.split("(")[0]
        assert family == _spark_family(hints[column]), f"{name}.{column}: {spark_type}"


def test_decimal_scales_hold_every_place_the_extract_carries():
    """The generator writes bonus_target_pct, storage_gb and cost_usd with six places.

    Silver holds the scale as written, so no cast can round. The notebook also
    checks this live, value by value; this pins the intent.
    """
    scales = {
        (name, column): int(kind.rstrip(")").split(",")[1])
        for name, columns in SCHEMA.items()
        for column, kind in columns
        if kind.startswith("decimal")
    }
    assert scales == {
        ("hr_compensation", "bonus_target_pct"): 6,
        ("usage_daily", "storage_gb"): 6,
        ("ai_usage_event", "cost_usd"): 6,
        ("fin_actual", "amount_usd"): 2,
    }
