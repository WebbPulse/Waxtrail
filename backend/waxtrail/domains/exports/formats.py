"""Export file formats: JSON Lines and CSV, each carrying every record field exactly as queried."""

from __future__ import annotations

import csv
import io
import json
from typing import TYPE_CHECKING, Final, Literal, Protocol

from waxtrail.domains.events.chain import HASHED_FIELDS

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic import JsonValue

type ExportFormat = Literal["csv", "jsonl"]

CSV_COLUMNS: Final = (*HASHED_FIELDS, "prev_hash", "hash")
"""The CSV header: every field an event record can carry."""

CONTENT_TYPES: Final[Mapping[ExportFormat, str]] = {
    "csv": "text/csv; charset=utf-8",
    "jsonl": "application/x-ndjson",
}
"""Each format's media type."""


class RecordFormatter(Protocol):
    """Turns event records into one file's bytes."""

    def header(self) -> bytes:
        """Return the bytes the file starts with.

        Returns:
            The header, empty when the format has none.
        """
        ...

    def record(self, record: Mapping[str, JsonValue]) -> bytes:
        """Render one event.

        Args:
            record: The event record, as `GET /v1/events` returns it.

        Returns:
            The event's line, with its line ending.
        """
        ...


class JsonLinesFormatter:
    """One JSON object per line, equal to the object `GET /v1/events` returns."""

    def header(self) -> bytes:
        """Return nothing: JSON Lines has no header.

        Returns:
            No bytes.
        """
        return b""

    def record(self, record: Mapping[str, JsonValue]) -> bytes:
        """Render one event as a JSON line.

        Args:
            record: The event record.

        Returns:
            The line.
        """
        return json.dumps(dict(record), ensure_ascii=False, separators=(",", ":")).encode() + b"\n"


class CsvFormatter:
    """RFC 4180 rows: strings verbatim, absent fields empty, everything else as compact JSON."""

    def header(self) -> bytes:
        """Return the column names.

        Returns:
            The header row.
        """
        return self._row(CSV_COLUMNS)

    def record(self, record: Mapping[str, JsonValue]) -> bytes:
        """Render one event as a CSV row.

        Args:
            record: The event record.

        Returns:
            The row.

        Raises:
            ValueError: When the record carries a field with no column, which would be lost.
        """
        unknown = set(record) - set(CSV_COLUMNS)
        if unknown:
            message = f"event fields without a CSV column: {sorted(unknown)}"
            raise ValueError(message)
        return self._row(tuple(self._cell(record.get(name)) for name in CSV_COLUMNS))

    @staticmethod
    def _cell(value: JsonValue) -> str:
        """Render one field.

        Args:
            value: The field's value, None when the event does not carry it.

        Returns:
            The cell's text.
        """
        if value is None:
            return ""
        if isinstance(value, str):
            return value
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    @staticmethod
    def _row(cells: tuple[str, ...]) -> bytes:
        """Quote and join one row.

        Args:
            cells: The cells.

        Returns:
            The row, ending in CRLF.
        """
        buffer = io.StringIO(newline="")
        csv.writer(buffer).writerow(cells)
        return buffer.getvalue().encode()


def formatter(export_format: ExportFormat) -> RecordFormatter:
    """Return the formatter of a format.

    Args:
        export_format: The format.

    Returns:
        Its formatter.
    """
    return CsvFormatter() if export_format == "csv" else JsonLinesFormatter()
