"""Guards the single-contract invariant.

The canonical observation exists in two encodings (Pydantic for the contract,
Arrow for bulk). Nothing stops them drifting apart except this test, so drift is
a build failure rather than a silent correctness bug.
"""

from __future__ import annotations

import types
import typing
from datetime import datetime

import pyarrow as pa
import pytest

from airops.contracts.arrow_schema import CANONICAL_SCHEMA, REPRESENTATION_NOTES
from airops.contracts.models import CanonicalObservation, Source


def _unwrap_optional(annotation: object) -> tuple[object, bool]:
    """Return (inner_type, is_nullable) for `T | None`, else (T, False)."""
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        args = [a for a in typing.get_args(annotation) if a is not type(None)]
        return (args[0] if len(args) == 1 else annotation), True
    return annotation, False


# Python type -> the Arrow types we accept for it. Where more than one is listed,
# the narrowing is deliberate and must be justified in REPRESENTATION_NOTES.
ACCEPTED: dict[object, tuple[pa.DataType, ...]] = {
    str: (pa.string(),),
    bool: (pa.bool_(),),
    float: (pa.float64(), pa.float32()),
    datetime: (pa.timestamp("ms", tz="UTC"),),
    Source: (pa.string(),),
}


def test_field_names_and_order_match() -> None:
    assert list(CanonicalObservation.model_fields) == CANONICAL_SCHEMA.names


def test_nullability_matches() -> None:
    """Pydantic 'may be None' must equal Arrow 'nullable'."""
    mismatches = []
    for name, field in CanonicalObservation.model_fields.items():
        _, py_nullable = _unwrap_optional(field.annotation)
        arrow_nullable = CANONICAL_SCHEMA.field(name).nullable
        if py_nullable != arrow_nullable:
            mismatches.append(
                f"{name}: pydantic nullable={py_nullable} arrow nullable={arrow_nullable}"
            )
    assert not mismatches, "nullability drift:\n" + "\n".join(mismatches)


def test_types_are_compatible() -> None:
    problems = []
    for name, field in CanonicalObservation.model_fields.items():
        py_type, _ = _unwrap_optional(field.annotation)
        arrow_type = CANONICAL_SCHEMA.field(name).type
        accepted = ACCEPTED.get(py_type)
        if accepted is None:
            problems.append(f"{name}: no mapping rule for python type {py_type!r}")
        elif arrow_type not in accepted:
            problems.append(
                f"{name}: arrow {arrow_type} not in accepted {accepted} for {py_type!r}"
            )
    assert not problems, "type drift:\n" + "\n".join(problems)


def test_narrowed_types_are_documented() -> None:
    """If Arrow uses a narrower type than the Python annotation implies, the
    reason must be written down -- otherwise the next person cannot tell a
    deliberate optimisation from a bug."""
    undocumented = []
    for name, field in CanonicalObservation.model_fields.items():
        py_type, _ = _unwrap_optional(field.annotation)
        arrow_type = CANONICAL_SCHEMA.field(name).type
        widest = ACCEPTED.get(py_type, ())
        if widest and arrow_type != widest[0] and name not in REPRESENTATION_NOTES:
            undocumented.append(f"{name}: {py_type!r} -> {arrow_type} is undocumented")
    assert not undocumented, "undocumented narrowing:\n" + "\n".join(undocumented)


def test_enum_representation_is_documented() -> None:
    assert "source" in REPRESENTATION_NOTES


@pytest.mark.parametrize("note_field", list(REPRESENTATION_NOTES))
def test_notes_refer_to_real_fields(note_field: str) -> None:
    assert note_field in CanonicalObservation.model_fields
