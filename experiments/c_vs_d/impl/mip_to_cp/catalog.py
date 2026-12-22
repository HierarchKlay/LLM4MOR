"""Select integer MIPLIB instances and read optional, bounded modelling evidence."""

import csv
import hashlib
import re
from contextlib import contextmanager
from io import TextIOWrapper
from pathlib import Path
from zipfile import ZipFile

TOY_INDEX = Path("example/mip_to_cp/toy/index.csv")
_INDEX_NAMES = ("MIPLIB2017_index.csv", "MIPLIB2017_coverage.csv")
_COUNTS = {"binaries": "二元变量数", "integers": "一般整数变量数",
           "continuous": "连续变量数", "constraints": "约束数"}
_FLAGS = {"benchmark": "Benchmark_v2", "has_source": "有建模源码或同族模板",
          "has_ampl": "可由AMPL读取", "ampl_with_data": "AMPL有对应实例数据",
          "has_reference_mzn": "有MiniZinc源码", "has_description": "有问题描述"}


SUBTIERS = {
    "P1a": "AMPL 模型、实例数据和问题描述",
    "P1b": "AMPL 模型和实例数据",
    "P2a": "可直接匹配实例的模型，缺配套数据",
    "P2b": "AMPL 或 MathProg 同族模板",
    "P2c": "其他建模源码和问题描述",
    "P2d": "其他建模源码",
    "P2e": "仅定位到源码压缩包",
    "P3a": "问题描述和独立实例数据",
    "P3b": "较长的问题描述",
    "P3c": "简短的问题描述",
    "P3d": "仅独立实例数据",
    "P4": "仅 MPS 矩阵",
}


def _subtier(row):
    if row["tier"] == "P1":
        return "P1a" if row["has_description"] else "P1b"
    if row["tier"] == "P2":
        files = [path.strip().lower() for path in row["source_location"].split("|") if path.strip()]
        if files and all(path.endswith((".zip", ".tar.gz", ".tgz")) for path in files):
            return "P2e"
        match = row["source_match"].lower()
        if match.startswith(("matching model and mps", "instance named model", "matching neos submission")):
            return "P2a"
        if row["has_ampl"]:
            return "P2b"
        return "P2c" if row["has_description"] else "P2d"
    if row["tier"] == "P3":
        if row["has_instance_data"]:
            return "P3a" if row["has_description"] else "P3d"
        # Length is a reproducible proxy, not a semantic quality estimate.
        description = row["description"]
        if len(re.findall(r"[A-Za-z]+", description)) >= 12 or len(re.findall(r"[一-鿿]", description)) >= 24:
            return "P3b"
        return "P3c"
    return "P4"


@contextmanager
def _open_index(path):
    """Open the published CSV or the index member of its offline bundle."""
    if path.is_dir():
        candidates = [path / name for name in _INDEX_NAMES]
        path = next((candidate for candidate in candidates if candidate.is_file()), candidates[0])
    if path.suffix.lower() == ".zip":
        with ZipFile(path) as archive:
            for filename in _INDEX_NAMES:
                matches = [name for name in archive.namelist() if Path(name).name == filename]
                if len(matches) > 1:
                    raise ValueError(f"Ambiguous catalog in {path}: {matches}")
                if matches:
                    with archive.open(matches[0]) as raw, TextIOWrapper(
                        raw, encoding="utf-8-sig", newline=""
                    ) as stream:
                        yield stream
                    return
            raise ValueError(f"No MIPLIB index CSV in {path}")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield stream


def catalog_rows(index: Path, scope: str) -> list[dict]:
    """Rank original models with zero continuous variables in benchmark or collection.

    P1 has an AMPL-readable model plus instance data (possibly embedded). P2 has
    another MIP source or a family template. P3 has a description, a separate
    data file, or both. P4 has only the matrix under the blind protocol. Expert
    MiniZinc models are held out throughout; a separately indexed .dzn counts
    independently. Within subtiers prefer more types of evidence, then fewer
    variables, fewer constraints and instance name. These flags are
    catalog metadata: a run may lack the archive or filter a file's contents.
    """
    if scope not in ("benchmark", "collection"):
        raise ValueError("scope must be 'benchmark' or 'collection'")
    result = []
    seen = set()
    with _open_index(Path(index)) as stream:
        reader = csv.DictReader(stream)
        missing = {"实例", *_COUNTS.values(), *_FLAGS.values()} - set(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Missing catalog columns: {', '.join(sorted(missing))}")
        for raw in reader:
            name = (raw["实例"] or "").strip()
            if not name or name in seen:
                raise ValueError(f"Missing or duplicate instance at CSV line {reader.line_num}: {name!r}")
            if name in (".", "..") or any(c in name for c in ("/", "\\", ":", "\0")):
                raise ValueError(f"Invalid instance name in catalog: {name!r}")
            seen.add(name)
            row = {"instance": name}
            for key, column in _COUNTS.items():
                try:
                    row[key] = int(raw[column])
                    if row[key] < 0:
                        raise ValueError
                except (ValueError, TypeError):
                    raise ValueError(f"Invalid count for {name}, {column}: {raw[column]!r}") from None
            for key, column in _FLAGS.items():
                if raw[column] not in ("0", "1"):
                    raise ValueError(f"Invalid flag for {name}, {column}: {raw[column]!r}")
                row[key] = raw[column] == "1"
            if row["continuous"] or (scope == "benchmark" and not row["benchmark"]):
                continue
            data_note = raw.get("数据或状态") or ""
            has_data = row["ampl_with_data"] or any(
                part.strip().lower().endswith((".dzn", ".dat", ".dzn.gz", ".dat.gz"))
                for part in data_note.split("|")
            )
            description = _description(raw) if row["has_description"] else ""
            row["has_description"] = bool(description)
            if row["ampl_with_data"]:
                tier, reason = "P1", "AMPL-readable model and matching instance data"
            elif row["has_ampl"] or (row["has_source"] and not row["has_reference_mzn"]):
                tier, reason = "P2", "MIP modelling source or family template"
            elif row["has_description"] and has_data:
                tier, reason = "P3", "Problem description and indexed instance data"
            elif has_data:
                tier, reason = "P3", "Indexed instance data only"
            elif row["has_description"]:
                tier, reason = "P3", "Problem description only"
            else:
                tier, reason = "P4", "MPS only"
            row.update(tier=tier, tier_reason=reason, has_instance_data=has_data,
                       language=raw.get("源码语言", ""),
                       description=description, source_match=raw.get("源码匹配依据") or "",
                       group=raw.get("官网模型组", ""), source_location=raw.get("源码在models.zip中的位置") or "",
                       data_note=data_note, url=raw.get("官网实例页", ""))
            row["subtier"] = _subtier(row)
            row["subtier_reason"] = SUBTIERS[row["subtier"]]
            result.append(row)
    return sorted(result, key=lambda r: (
        r["subtier"], -(r["has_instance_data"] + r["has_description"]), r["binaries"] + r["integers"],
        r["constraints"], r["instance"],
    ))


def select_rows(index, scope, *, tiers=None, names=None, limit=None):
    """Filter by scope and tier, then preserve the requested order for named cases."""
    if limit is not None and limit < 1:
        raise ValueError("--limit must be positive")
    valid = {tier.lower(): tier for tier in (*SUBTIERS, "P1", "P2", "P3")}
    requested = set()
    for tier in tiers or ():
        key = tier.strip().lower()
        if key not in valid:
            raise ValueError(f"Unknown priority {tier!r}. Choose from {', '.join(valid.values())}")
        requested.add(valid[key])
    rows = catalog_rows(index, scope)
    if requested:
        rows = [r for r in rows if r["tier"] in requested or r["subtier"] in requested]
    if names is not None:
        selected = list(dict.fromkeys(name.strip() for name in names))
        if not selected or "" in selected:
            raise ValueError("Choose at least one nonempty instance name")
        by_name = {row["instance"]: row for row in rows}
        missing = [name for name in selected if name not in by_name]
        if missing:
            raise ValueError(f"Unknown or outside pure-integer {scope} and priority filters: {', '.join(missing)}")
        rows = [by_name[name] for name in selected]
    return rows[:limit]


# Limits include truncation markers. The first requested files take priority.
_FILE_CHARS = 12000
_TOTAL_CHARS = 32000
_ALLOWED = {".md", ".txt", ".lp", ".mod", ".dat", ".dzn", ".py", ".cpp",
            ".zpl", ".sas", ".smp", ".magma"}
_OUTPUT_DIRS = {"solution", "solutions", "results", "outputs", "output", "lessons",
                "runs", "c-structured", "a-native", "b-linear"}
_OUTPUT_NAME = re.compile(
    r"(?:^|[^a-z0-9])(?:sol|solu|solutions?|outputs?|results?|answers?|incumbents?|"
    r"verification|optimum|warm[-_ ]?starts?|known[-_ ]?(?:best|optimum|optimal|objective)|"
    r"best[-_ ]?(?:known|objective|bound)|optimal[-_ ]?(?:value|objective))(?=[^a-z0-9]|$)"
    r"|已知(?:解|最优)|参考解|最优解|答案", re.I,
)
# Check contents as well as paths so plain-text copies of solver output and
# annotated descriptions cannot expose their targets via common answer formats.
_ANSWER = re.compile(
    r"^\s*(?:=(?:opt|best|inf|unkn|unbd|unbounded)=|(?:solution|model)\s+status\s*[:=]|"
    r"(?:optimal|feasible|infeasible|unbounded)\s*$|(?:#{1,3}\s*)?solution for model\b|"
    r"=+\s*(?:UNSATISFIABLE|UNBOUNDED|UNKNOWN)\s*=+)"
    r"|\b(?:known[-_ ]+(?:optimum|optimal|objective)|optimal[-_ ]+(?:objective|value)|"
    r"best[-_ ]+(?:known|objective|bound|solution)|objective[-_ ]+(?:value|bound)|incumbent|"
    r"optimal[-_ ]+solution|objval|optimum)\s*(?:(?:is|of|at)\s+|[:=]\s*)?[-+]?\d"
    r"|^\s*[#%*]?\s*(?:objective|_objective|opt|optimal|best)\s*[:=]\s*"
    r"[-+]?[\d.]+(?:[eE][-+]?\d+)?\s*[;,]?\s*$"
    r'|"(?:objective|objectiveValue|bestObjectiveBound)"\s*:\s*[-+]?\d'
    r"|^\s*(?:best |optimal )?solution\s*[:=]\s*\S"
    r"|(?:最优(?:值|解|目标)|已知最好(?:值|解)|参考目标值)\s*[:：=为是]?\s*[-+]?\d",
    re.I | re.M,
)
_MZN_SOURCE = re.compile(
    r"^\s*(?:solve\s+(?:satisfy|minimize|maximize)\b|include\s+\"[^\"\n]+\.mzn\"|"
    r"constraint\s+(?:forall\s*\(|all_different\s*\(|alldifferent\s*\())",
    re.I | re.M,
)
_TRUNCATED = "\n[TRUNCATED: only a prefix of this file is included]"


def looks_like_answer(text: str) -> bool:
    """Apply the answer filter used for supplemental text and optional raw samples."""
    return _ANSWER.search(text) is not None or "mipcp_postrun_lessons" in text.lower()


_EXCLUDED = frozenset(Path(__file__).with_name("excluded_material.sha256").read_text().split())
_RESEARCH_DIRS = {"lessons","runs","r1_snapshot","offline_research","benchmark_research",
                  "a-native","c-structured","reviews","routing","review","outputs","solutions","results"}


def is_lesson(name, text):
    """Also reject exported lessons renamed as a normal evidence file."""
    lower = text.lower()
    parts = set(re.split(r"[!\\/]", str(name).lower()))
    return ("mipcp_postrun_lessons" in lower or "mipcp_benchmark_research" in lower
            or bool(_RESEARCH_DIRS & parts)
            or hashlib.sha256(text.strip().encode()).hexdigest() in _EXCLUDED
            or hashlib.sha256(text.encode()).hexdigest() in _EXCLUDED)


def _description(raw):
    # Keep both the translated description and the usually longer source excerpt.
    # Remove historical solver performance and provenance boilerplate before ranking.
    parts = []
    for key in ("中文问题简介", "官网简介开头"):
        text = (raw.get(key) or "").strip()
        text = re.split(r"\b(?:(?:reported |the problem was )?solved\b|imported from miplib)", text,
                        maxsplit=1, flags=re.I)[0].strip()
        if text and text not in parts and not looks_like_answer(text) and not _MZN_SOURCE.search(text):
            parts.append(text)
    return "\n".join(parts)


def load_evidence(files: list[Path], *, allow_reference_mzn: bool = False,
                  file_chars: int = _FILE_CHARS, total_chars: int = _TOTAL_CHARS) -> dict[str, str]:
    """Read supplementary text without executing it. Keys are supplied path strings.

    Known-answer artifacts and unsupported types are omitted. MiniZinc source
    requires explicit opt-in; its .dzn data can be supplied independently.
    Explicit inputs that cannot be opened raise OSError. A per-file and total
    character budget limit the prompt; a shortened file is marked in its value.
    """
    result = {}
    remaining = total_chars
    for item in files:
        path = Path(item)
        suffix = path.suffix.lower()
        if str(path) in result:
            continue
        if not allow_reference_mzn and ".mzn" in [ext.lower() for ext in path.suffixes]:
            continue
        if suffix not in _ALLOWED and not (allow_reference_mzn and suffix == ".mzn"):
            continue
        if any(_OUTPUT_NAME.search(p.name) or any(part.lower() in _OUTPUT_DIRS for part in p.parts[:-1])
               for p in (path, path.resolve())):
            continue
        budget = min(remaining, file_chars)
        if budget <= len(_TRUNCATED):
            break
        with path.open(encoding="utf-8-sig", errors="replace") as src:
            content = src.read(budget + 1)
        if "\0" in content or is_lesson(path, content) or looks_like_answer(content) or (not allow_reference_mzn and _MZN_SOURCE.search(content)):
            continue
        if len(content) > budget:
            content = content[:budget - len(_TRUNCATED)] + _TRUNCATED
        result[str(path)] = content
        remaining -= len(content)
    return result
