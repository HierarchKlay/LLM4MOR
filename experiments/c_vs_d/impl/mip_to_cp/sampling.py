"""Bounded, read-only source retrieval for the blind D arm.

The model can request only an opaque handle from the current filtered snapshot.
Neither sampling nor a follow-up query opens a model-supplied file name.
"""
import hashlib
import json
from pathlib import Path

from .attachments import archive_evidence, extracted_evidence
from .catalog import _TRUNCATED
from .shared import _prompt_evidence, _public_evidence


EVIDENCE_LIMIT = 24_000
EVIDENCE_FILE_LIMIT = 12_000
EVIDENCE_FILES = 12


def indexed_evidence(row, path, extended=True):
    """Keep the C blind filters, including the holdout of reference MiniZinc files."""
    evidence = {}
    if row.get("description"):
        evidence["catalog-description"] = row["description"]
    if path:
        path = Path(path)
        if path.is_symlink():
            raise ValueError("The models directory or archive may not be a symlink")
        if path.is_dir():
            evidence.update(extracted_evidence(path, row, extended=extended))
        elif path.is_file():
            evidence.update(archive_evidence(path, row, extended=extended))
    return _prompt_evidence(_public_evidence(evidence))


def _excerpt(text, limit):
    if len(text) <= limit:
        return text
    marker = "\n[Excerpt: middle omitted]\n"
    if limit <= len(marker) + 1:
        return text[:limit]
    keep = limit - len(marker)
    head = keep * 3 // 4
    return text[:head] + marker + text[-(keep - head):]


def _sample(text, limit):
    """Include head, middle and tail in the same budget, even for a single long line."""
    if len(text) <= limit:
        return text, len(text)
    # Reserve a little space for two offset markers inside the character budget.
    width = (limit - 96) // 3
    offsets = (0, (len(text) - width) // 2, len(text) - width)
    snippets = [text[start:start+width] for start in offsets]
    sample = snippets[0] + "".join(f"\n[… offset {i}]\n{part}"
                                   for i, part in zip(offsets[1:], snippets[1:]))
    return sample, 3 * width


def source_context(evidence, extended=True):
    """Return the exact preview and the *same* filtered texts for optional retrieval."""
    # Apply the blind filters to direct callers, too. Labels from indexed_evidence
    # are already anonymous and keep the same order and identifiers.
    evidence = _prompt_evidence(_public_evidence(evidence))
    matrix_names = {"original.mps", "B-linear/model.fzn"}
    items = sorted(evidence.items(), key=lambda item: item[0] not in matrix_names)[:EVIDENCE_FILES]
    sources = {name: text.removesuffix(_TRUNCATED) if extended else text for name, text in items}
    remaining = EVIDENCE_LIMIT
    sizes = {}
    for name, content in sorted(sources.items(), key=lambda item: len(item[1])):
        limit = min(EVIDENCE_FILE_LIMIT, remaining // (len(items) - len(sizes)))
        sizes[name] = min(len(content), limit)
        remaining -= sizes[name]
    files = []
    for name, content in sources.items():
        item = dict(source=_excerpt(name, 300), received_chars=len(content))
        if extended:
            sample, chars = _sample(content, sizes[name])
            item.update(text=sample, sampled_chars=chars, prefix_only=evidence[name].endswith(_TRUNCATED),
                        coverage="complete available text" if chars == len(content) else "head, middle, tail")
        else:
            item["text"] = _excerpt(content, sizes[name])
        files.append(item)
    return {"omitted_files": len(evidence) - len(items), "files": files}, sources


def _evidence_preview(evidence, extended=True):
    return source_context(evidence, extended)[0]


def evidence_stats(evidence, extended=True):
    """Local audit counts and a fingerprint without raw text, local paths or query strings."""
    preview, sources = source_context(evidence, extended)
    files = preview["files"]
    digest = hashlib.sha256()
    sampled = partial = 0
    for item in files:
        content = sources[item["source"]]
        digest.update(json.dumps([item["source"], content], ensure_ascii=False).encode())
        truncated = content.endswith(_TRUNCATED)
        sample_size = item.get("sampled_chars")
        if sample_size is None:
            sample_size = len(item["text"].replace("\n[Excerpt: middle omitted]\n", "").removesuffix(_TRUNCATED))
        sampled += sample_size
        partial += int(item.get("prefix_only", False) or truncated or sample_size < len(content))
    return dict(files=len(files), available_chars=sum(len(v.removesuffix(_TRUNCATED)) for v in sources.values()),
                sampled_chars=sampled, partial_files=partial, sha256=digest.hexdigest())


def source_page(query, sources, limit):
    """Return a compact JSON page, with a cursor in Unicode characters, not UTF-8 bytes."""
    if not isinstance(query, dict) or query.get("kind") != "source" or set(query) - {
            "kind", "source", "offset", "count", "match"}:
        raise ValueError("Invalid source query fields")
    name, match = query.get("source"), query.get("match", "")
    if not isinstance(name, str) or name not in sources:
        raise ValueError("Use a source handle from supplemental_evidence.files")
    offset, count = query.get("offset", 0), query.get("count", 4096)
    text = sources[name]
    if type(offset) is not int or not 0 <= offset <= len(text):
        raise ValueError("Source offset must be a valid zero-based character position")
    if type(count) is not int or not 1 <= count <= EVIDENCE_FILE_LIMIT:
        raise ValueError(f"Source count must be an integer from 1 to {EVIDENCE_FILE_LIMIT}")
    if not isinstance(match, str) or len(match) > 200:
        raise ValueError("Source match must be a literal substring of at most 200 characters")
    start = text.find(match, offset) if match else offset
    page = dict(kind="source", source=name, available_chars=len(text), found=start >= 0,
                offset=start if start >= 0 else None)
    section = text[start:start+count] if start >= 0 else ""
    while True:
        end = start + len(section)
        page.update(text=section, next_offset=end if 0 <= end < len(text) else None)
        encoded = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) <= limit:
            return encoded
        # JSON escaping can expand the payload up to six-fold. Avoid cutting JSON in half.
        if len(section) < 2:
            raise ValueError("Query result budget is too small")
        section = section[:len(section) // 2]
