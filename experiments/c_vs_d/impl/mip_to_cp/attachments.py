"""Read explicitly indexed files from the MIPLIB models archive or an extracted tree."""

import gzip
import io
import stat
import tarfile
from collections import defaultdict
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from .catalog import _ALLOWED, _FILE_CHARS, _OUTPUT_NAME, load_evidence


# Enough bytes to decide whether a UTF-8 text exceeds the shared character budget.
_EXTENDED_CHARS = 1_000_000
_NESTED_BYTES = 64 * 1024 * 1024
_TAR_BYTES = 256 * 1024 * 1024
_MAX_ATTACHMENTS = 12


def _safe_name(name):
    return (bool(name) and not name.startswith("/") and "\\" not in name
            and ":" not in name and "\0" not in name
            and all(part not in ("", ".", "..") for part in name.split("/")))


def _targets(row, allow_reference_mzn):
    """Resolve data notes relative to the nested archive named in the source field."""
    sources = [s.strip() for s in row.get("source_location", "").split("|") if s.strip()]
    nested = {s.split("!", 1)[0] for s in sources if "!" in s}
    locations = list(sources)
    for data in row.get("data_note", "").split("|"):
        data = data.strip()
        if not data.lower().endswith((".dat", ".dzn", ".dat.gz", ".dzn.gz")):
            continue  # Other data notes are free-form descriptions.
        if "!" not in data and len(nested) == 1:
            data = f"{next(iter(nested))}!{data}"
        locations.append(data)

    result = []
    for location in dict.fromkeys(locations):
        parts = location.split("!")
        if len(parts) > 2 or not all(map(_safe_name, parts)):
            continue
        if len(parts) == 2 and _OUTPUT_NAME.search(PurePosixPath(parts[0]).name):
            continue
        member = parts[-1].removesuffix(".gz")
        suffix = PurePosixPath(member).suffix.lower()
        if suffix in _ALLOWED or (allow_reference_mzn and suffix == ".mzn"):
            result.append((parts[0], parts[1] if len(parts) == 2 else None))
            if len(result) == _MAX_ATTACHMENTS:
                break
    return result


def _prefix(raw, name, extended):
    limit = 4 * ((_EXTENDED_CHARS if extended else _FILE_CHARS) + 1) + 3
    if name.endswith(".gz"):
        with gzip.GzipFile(fileobj=raw) as decoded:
            return decoded.read(limit)
    return raw.read(limit)


def _zip_files(archive, names, extended):
    found = {}
    for name in names:
        try:
            entry = archive.getinfo(name)
        except KeyError:
            continue
        if entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16):
            continue
        with archive.open(entry) as raw:
            found[name] = _prefix(raw, name, extended)
    return found


def _nested_files(outer, container, names, extended):
    try:
        entry = outer.getinfo(container)
    except KeyError:
        return {}
    if entry.is_dir() or stat.S_ISLNK(entry.external_attr >> 16):
        return {}
    if entry.file_size > _NESTED_BYTES:
        raise ValueError(f"Nested archive exceeds {_NESTED_BYTES} bytes: {container}")
    with outer.open(entry) as raw:
        return _read_container(raw, container, names, extended)


def _read_container(raw, container, names, extended):
    if container.endswith(".zip"):
        with ZipFile(io.BytesIO(raw.read(_NESTED_BYTES + 1))) as archive:
            return _zip_files(archive, names, extended)
    if container.endswith((".tar.gz", ".tgz")):
        found = {}
        with tarfile.open(fileobj=raw, mode="r|gz") as archive:
            for member in archive:
                if member.offset_data + member.size > _TAR_BYTES:
                    raise ValueError(f"Nested tar exceeds {_TAR_BYTES} decoded bytes: {container}")
                # tar archives created with 'tar ... .' commonly include a './' prefix.
                name = member.name.removeprefix("./")
                if name in names and member.isfile():
                    with archive.extractfile(member) as content:
                        found[name] = _prefix(content, name, extended)
                    if len(found) == len(names):
                        break
        return found
    return {}


def archive_evidence(path: Path, row: dict, *, allow_reference_mzn: bool = False,
                     extended: bool = False) -> dict[str, str]:
    """Return indexed source/data previews keyed by stable models.zip!member labels.

    Supports an explicit file in the main ZIP, and a single nested ZIP or
    tar.gz nominated via 'outer!member'. Plain gzip-wrapped files are supported
    as well. Archive-only family notes and missing members yield no evidence.
    Only bounded previews of up to 12 named regular entries reach the local file reader.
    """
    targets = _targets(row, allow_reference_mzn)
    if not targets:
        return {}
    previews = {}
    nested = defaultdict(set)
    with ZipFile(path) as archive:
        plain = [name for name, inner in targets if inner is None]
        for name, payload in _zip_files(archive, plain, extended).items():
            previews[(name, None)] = payload
        for container, inner in targets:
            if inner is not None:
                nested[container].add(inner)
        for container, names in nested.items():
            for name, payload in _nested_files(archive, container, names, extended).items():
                previews[(container, name)] = payload

    return _filter_previews(targets, previews, "models.zip!", allow_reference_mzn, extended)


def extracted_evidence(root: Path, row: dict, allow_reference_mzn: bool = False, *,
                       extended: bool = False) -> dict[str, str]:
    """Read only the named regular files inside an extracted models.zip tree."""
    root = Path(root).resolve()
    targets = _targets(row, allow_reference_mzn)
    previews = {}
    nested = defaultdict(set)
    for container, inner in targets:
        if inner is not None:
            nested[container].add(inner)
    for name in dict.fromkeys(container for container, _ in targets):
        path = root / name
        # Reject symlink aliases to other files, even aliases within this directory.
        if not path.is_file() or path.resolve() != path:
            continue
        if name in nested and path.stat().st_size > _NESTED_BYTES:
            raise ValueError(f"Nested archive exceeds {_NESTED_BYTES} bytes: {name}")
        with path.open("rb") as raw:
            if name in nested:
                for inner, payload in _read_container(raw, name, nested[name], extended).items():
                    previews[(name, inner)] = payload
            else:
                previews[(name, None)] = _prefix(raw, name, extended)
    return _filter_previews(targets, previews, "models/", allow_reference_mzn, extended)


def _filter_previews(targets, previews, prefix, allow_reference_mzn, extended):
    with TemporaryDirectory(prefix="mipcp-evidence-") as tmp:
        # Mirror only vetted relative names under private directories so the
        # local reader also applies its directory, filename and content filters.
        labels = {}
        for index, target in enumerate(targets):
            if target not in previews:
                continue
            parts = [part for part in target if part is not None]
            parts[-1] = parts[-1].removesuffix(".gz")
            local = Path(tmp, str(index), *parts)
            local.parent.mkdir(parents=True, exist_ok=True)
            local.write_bytes(previews[target])
            labels[str(local)] = prefix + "!".join(part for part in target if part is not None)
        limits = dict(file_chars=_EXTENDED_CHARS, total_chars=_EXTENDED_CHARS * _MAX_ATTACHMENTS) if extended else {}
        filtered = load_evidence([Path(name) for name in labels], allow_reference_mzn=allow_reference_mzn, **limits)
        return {labels[name]: text for name, text in filtered.items()}
