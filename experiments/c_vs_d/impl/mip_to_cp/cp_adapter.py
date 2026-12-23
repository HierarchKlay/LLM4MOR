"""Blind CP arm for new cases. The public r2 rules are fixed, with no routing."""
import os
from pathlib import Path
import re

from .generate import _MZN_TOKENS, _visible_model
from .protocol import file_hash
from .runner import solve
from .shared import verify_run

CP_PROMPT = Path(__file__).with_name("cp_prompt.txt").read_text(encoding="utf-8")
CP_BACKEND = "MiniZinc + CP-SAT"
CP_HINT = ("Copy the DZN declarations through offset and the objective and solve items. "
           "Expose x[1..n] with :: add_to_output. Use declarative integer or Boolean constraints "
           "and literal standard library includes only. No other strings, custom output, "
           "annotations, quoted identifiers, external I/O or custom definitions.")

_FORBIDDEN = re.compile(
    r"\b(?:output|output_only|predicate|function|test|annotation|ann|float|string|"
    r"file_path|abort|assert|input|stdin|stdout|stderr|system|exec|shell|getenv|"
    r"(?:mzn_|read|write|trace|show|warm_start|output_)\w*)\b")
_X = re.compile(r"\barray \[ 1 \. \. n \] of var [^;:]+: x : : add_to_output\b")


def cp_guard(canonical, source):
    """Reject external dependencies before compilation. Allow an alternative x channel."""
    visible = _visible_model(source)  # validates each include against the standard whitelist
    tokens = [t for t in _MZN_TOKENS.finditer(source) if t.lastgroup != "comment"]
    for i, token in enumerate(tokens):
        if token.lastgroup == "string" and i > 0 and tokens[i-1][0] == "include":
            continue
        if token.lastgroup in ("string", "quoted") or token[0] in ("'", '"', "\0"):
            raise ValueError("CP guard: " + CP_HINT)
    body = re.sub(r"\binclude\s+;", "", visible)
    body = " ".join(body.split())
    head = _visible_model(canonical.split("array[1..n] of var int: x", 1)[0])
    tail = _visible_model(canonical[canonical.index("var int: objective"):])
    if (not body.startswith(head) or not body.endswith(tail) or _FORBIDDEN.search(body)
            or not _X.search(body) or body.count(": :") != 1):
        raise ValueError("CP guard: " + CP_HINT)
    return body != _visible_model(canonical)


def solve_cp_trial(model, source, folder, budget):
    """Run a single CP candidate and check its original-column projection independently."""
    result = solve(folder, minizinc=os.environ["MIPCP_MINIZINC"], solver="cp-sat",
                   seconds=budget, workers=1, seed=0, cp_search="free",
                   rel_gap=0.0, log_level="detail")
    result.update(backend=CP_BACKEND, version=result.get("solver_version"),
                  cp_started=result.get("backend_num_workers") == 1,
                  valid=False, model_sha256=file_hash(folder / "model.mzn"))
    result.setdefault("solve_seconds", None)
    result.setdefault("flatten_seconds", None)
    if (folder / "model.fzn").is_file():
        result["fzn_sha256"] = file_hash(folder / "model.fzn")
    if not result["cp_started"] and result["status"] == "INFEASIBLE":
        # MiniZinc can detect a contradiction before it ever launches the backend.
        result.update(status="COMPILE_INFEASIBLE",
                      diagnostic="展平阶段检出矛盾，未取得 CP-SAT 的不可行证明。请复核改写。")
        result.pop("proof_seconds", None)
    elif result.get("watchdog"):
        result.update(diagnostic="CP-SAT watchdog interrupted the attempt.", infrastructure_error=True)
    elif not result["cp_started"] and result["status"] != "ERROR":
        result.update(diagnostic="No single-worker CP-SAT run confirmed in the solver log.")
    verify_run(result, model, source, folder, os.environ["MIPLIB_SOLCHECKER"])
    checker = result.get("official_checker")
    if checker and checker.get("returncode") != 0:
        result.update(status="ERROR", infrastructure_error=True)
    return result
