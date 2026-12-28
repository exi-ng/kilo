"""The options of a stream (EXI 1.0 §5.4)."""

from dataclasses import dataclass


class Unsupported(Exception):
    """Something EXI has and Kilo does not."""


@dataclass(frozen=True, slots=True)
class Options:
    strict: bool = False
    comments: bool = False
    pis: bool = False
    dtd: bool = False
    prefixes: bool = False
    lexical_values: bool = False
    fragment: bool = False
    self_contained: bool = False
    value_max_length: int | None = None
    value_partition_capacity: int | None = None
    # EXI 1's schemaId: "" means the built-in types alone.
    grammar_id: str | None = None
    byte_aligned: bool = False
    xml11: bool = False
    xsd11: bool = False
