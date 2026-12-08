"""Read MIPLIB objective references for post-run comparison on the original MPS."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path


def read_references(path: Path) -> dict:
    """Read the official .solu text format, preserving the printed objective values."""
    result = {}
    numeric = {"=opt=", "=best="}
    nonnumeric = {"=inf=", "=feas=", "=unbd=", "=unkn="}
    with Path(path).open(encoding="utf-8-sig") as stream:
        for number, line in enumerate(stream, 1):
            fields = line.partition("#")[0].split()
            if not fields:
                continue
            tag = fields[0].lower()
            if not ((tag in numeric and len(fields) == 3) or
                    (tag in nonnumeric and len(fields) == 2)):
                raise ValueError(f"{path}:{number}: malformed or unsupported .solu entry")
            name = fields[1]
            if name in result:
                raise ValueError(f"{path}:{number}: duplicate reference for {name}")
            objective = fields[2] if tag in numeric else None
            if objective is not None:
                try:
                    Fraction(objective)
                except (ValueError, ZeroDivisionError) as exc:
                    raise ValueError(f"{path}:{number}: invalid reference objective {objective!r}") from exc
            result[name] = {"status": tag.strip("="), "objective": objective}
    return result


def compare_reference(run: dict, reference: dict | None, sense: str) -> dict:
    """Compare only verified incumbents or definitive solver statuses. No reference is a cutoff."""
    def outcome(status, reason):
        return {"status": status, "reason": reason}

    if sense not in ("min", "max"):
        raise ValueError(f"Unrecognized objective sense: {sense!r}")
    if not reference or reference["status"] == "unkn":
        return outcome("NO_COMPARISON", "No applicable MIPLIB reference is available.")

    known = reference["status"]
    status = run.get("status")
    if status not in ("OPTIMAL", "FEASIBLE", "INFEASIBLE", "UNBOUNDED") or run.get("verification") == "FAIL":
        return outcome("NO_COMPARISON", "The run provided no usable incumbent or proof.")
    if status in ("OPTIMAL", "FEASIBLE") and (
        run.get("verification") != "PASS" or run.get("original_objective") is None
    ):
        return outcome("NO_COMPARISON", "No independently verified original objective is available.")

    if status == "INFEASIBLE":
        if known == "inf":
            return outcome("MATCH", "Both report infeasibility.")
        return outcome("CONTRADICTION", "The run reports infeasibility for a known feasible instance.")
    if known == "inf":
        return outcome("CONTRADICTION", "The run reports feasibility for a known infeasible instance.")
    if status == "UNBOUNDED":
        if known == "unbd":
            return outcome("MATCH", "Both report an unbounded objective.")
        if known == "opt":
            return outcome("CONTRADICTION", "A finite reference optimum conflicts with unboundedness.")
        return outcome("CONSISTENT", "Known feasibility is compatible with an unbounded objective.")
    if known == "unbd":
        if status == "OPTIMAL":
            return outcome("CONTRADICTION", "The run reports a finite optimum for a known unbounded instance.")
        return outcome("CONSISTENT", "A feasible incumbent is compatible with an unbounded objective.")
    if known == "feas":
        return outcome("CONSISTENT", "The verified incumbent agrees with known feasibility.")

    value = Fraction(run["original_objective"])
    target = Fraction(reference["objective"])
    # MIPLIB testscript v1.0.4: evalrun.sh (LINTOL), parse.awk (reltol).
    tolerance = max(Fraction(1, 10_000), abs(target) / 1_000_000)
    improvement = (target - value) if sense == "min" else (value - target)
    if abs(improvement) <= tolerance:
        return outcome("MATCH", "The verified objective matches the reference value within MIPLIB tolerance.")
    if improvement > 0:
        if known == "best":
            return outcome("IMPROVED_BEST_KNOWN", "The verified incumbent improves on the published best-known value.")
        return outcome("CONTRADICTION", "The verified incumbent improves on a published optimum beyond tolerance.")
    if status == "OPTIMAL":
        return outcome("CONTRADICTION", "The claimed optimum is worse than a known feasible objective beyond tolerance.")
    return outcome("CONSISTENT", "The feasible incumbent is worse than the reference value.")
