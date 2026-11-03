"""Read subindustry labels from one exact Wikimedia component revision HTML."""

from __future__ import annotations

from us_stock_quant.infrastructure.wikimedia_sp500_provider import (
    _expand_table,
    _HtmlTableParser,
    _ticker,
)


def parse_component_subindustries(raw: bytes) -> dict[str, str]:
    if type(raw) is not bytes or not raw:
        raise ValueError("Wikimedia subindustry table is unreadable")
    try:
        parser = _HtmlTableParser()
        parser.feed(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ValueError("Wikimedia subindustry table is unreadable") from error
    for table in parser.tables:
        matrix, header_rows = _expand_table(table)
        if not matrix or not header_rows:
            continue
        labels = [
            " ".join(
                dict.fromkeys(
                    matrix[row][column].strip().lower()
                    for row in range(header_rows)
                    if matrix[row][column].strip()
                )
            )
            for column in range(len(matrix[0]))
        ]
        symbol_index = next(
            (index for index, label in enumerate(labels) if label in {"symbol", "ticker symbol"}),
            None,
        )
        subindustry_index = next(
            (
                index
                for index, label in enumerate(labels)
                if label in {"gics sub-industry", "gics sub industry"}
            ),
            None,
        )
        if symbol_index is None or subindustry_index is None:
            continue
        result: dict[str, str] = {}
        seen: set[str] = set()
        for row in matrix[header_rows:]:
            ticker = _ticker(row[symbol_index])
            if not ticker:
                continue
            if ticker in seen:
                raise ValueError("Wikimedia subindustry ticker is ambiguous")
            seen.add(ticker)
            label = row[subindustry_index].strip()
            if label:
                result[ticker] = label
        return result
    raise ValueError("Wikimedia subindustry table is missing")
