"""Bounded lookups into the parsed MPS using original row and column ordinals."""

import json
from itertools import islice

from .mps import Model


_PAGE_SIZE = 32


def normalize_query(query: dict) -> dict:
    if not isinstance(query, dict) or set(query) - {"kind", "start", "count", "match", "offset"}:
        raise ValueError("Invalid lookup query fields")
    kind = query.get("kind")
    if kind not in ("rows", "columns"):
        raise ValueError("Lookup kind must be rows or columns")
    start, count = query.get("start", 1), query.get("count", 4)
    if type(start) is not int or start < 1:
        raise ValueError("Lookup start must be a positive original MPS ordinal")
    if type(count) is not int or not 1 <= count <= 12:
        raise ValueError("Lookup count must be an integer from 1 to 12")
    match, offset = query.get("match", ""), query.get("offset", 0)
    if not isinstance(match, str) or len(match) > 200:
        raise ValueError("Lookup match must be a name prefix of at most 200 characters")
    if type(offset) is not int or offset < 0:
        raise ValueError("Lookup offset must be a nonnegative integer")
    return dict(kind=kind, start=start, count=count, match=match, offset=offset)


def lookup(model: Model, query: dict) -> dict:
    """Scan from 1-based start and return at most 32 nonzeros per match, skipping offset."""
    query = normalize_query(query)
    rows = query["kind"] == "rows"
    count, offset = query["count"], query["offset"]
    indices = range(query["start"] - 1, len(model.rows) if rows else len(model.names))
    matches = (i for i in indices if (model.rows[i].name if rows else model.names[i])
               .startswith(query["match"]))
    selected = list(islice(matches, count))
    following = next(matches, None)
    entries = {}
    for i in selected:
        if rows:
            row = model.rows[i]
            lower, upper = row.lower, row.upper
            terms = [{"column_id": j + 1, "column_name": model.names[j], "coefficient": str(a)}
                     for j, a in row.terms[offset:offset + _PAGE_SIZE]]
            entry = dict(name=row.name, terms=terms, total=len(row.terms))
        else:
            lower, upper = model.bounds[i]
            entry = dict(name=model.names[i], objective_coefficient=str(model.costs[i]),
                         incidents=[], total=0)
        entry.update(id=i + 1, lower=None if lower is None else str(lower),
                     upper=None if upper is None else str(upper), offset=offset)
        entries[i] = entry

    if not rows and entries:
        # Scan the sparse matrix once for all selected columns. Keep only this page
        # and a counter per requested column; a full column index can be enormous.
        for i, row in enumerate(model.rows):
            for j, coefficient in row.terms:
                entry = entries.get(j)
                if entry is None:
                    continue
                index = entry["total"]
                if offset <= index < offset + _PAGE_SIZE:
                    entry["incidents"].append(dict(row_id=i + 1, row_name=row.name,
                                                   coefficient=str(coefficient)))
                entry["total"] = index + 1

    for entry in entries.values():
        total = entry["total"]
        entry["next_offset"] = offset + _PAGE_SIZE if offset + _PAGE_SIZE < total else None
        entry["truncated"] = total > len(entry["terms"] if rows else entry["incidents"])
    return dict(kind=query["kind"], entries=list(entries.values()),
                truncated=following is not None, next_start=None if following is None else following + 1)


def query_page(result: dict, limit: int) -> str:
    """Preserve valid JSON and resumable cursors if the caller's budget is smaller."""
    page = dict(result)
    text = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
    if len(text) <= limit:
        return text
    entries = list(page.get("entries", []))
    while len(entries) > 1:
        next_start = entries.pop()["id"]
        page.update(entries=entries, truncated=True, next_start=next_start)
        text = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
        if len(text) <= limit:
            return text
    if entries:
        entry = dict(entries[0])
        key = "terms" if page["kind"] == "rows" else "incidents"
        terms = list(entry[key])
        page.update(entries=[entry], truncated=True)
        while len(terms) > 1:
            terms.pop()
            entry.update({key: terms}, truncated=True, next_offset=entry["offset"] + len(terms))
            text = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
            if len(text) <= limit:
                return text
    return json.dumps({"truncated": True, "reason": "A record exceeds the query budget."})
