"""Optional HiGHS baseline on the original MPS, independent of the CP translation."""

import gzip
import math
import shutil
import tempfile
import threading
import time
from pathlib import Path


# HiGHS shares one thread scheduler within a process. A later run can request a
# different worker count after the preceding solve releases its scheduler.
_scheduler_lock = threading.Lock()


def solve_mip(path: Path, directory: Path, *, seconds: float, workers: int) -> dict:
    """Return JSON-safe solver results. Variable values are left unrounded for verification."""
    result = {
        "backend": "HiGHS", "version": None, "status": "ERROR", "seconds": 0.0,
        "objective": None, "bound": None, "values": None, "diagnostic": None,
    }
    try:
        import highspy
    except (ImportError, OSError) as exc:
        result.update(status="UNAVAILABLE", diagnostic=f"Could not load highspy: {exc}")
        return result

    try:
        solver = highspy.Highs()
        result["version"] = solver.version()
        if not math.isfinite(seconds) or seconds < 0 or workers < 1:
            raise ValueError("seconds must be finite and nonnegative, and workers must be positive")
        options = {
            "output_flag": False, "time_limit": float(seconds), "threads": workers,
            "mip_rel_gap": 0.0, "mip_abs_gap": 0.0,
        }
        for name, value in options.items():
            if solver.setOptionValue(name, value) != highspy.HighsStatus.kOk:
                raise ValueError(f"HiGHS rejected {name}={value}")

        path = Path(path)
        if path.suffix.lower() == ".gz":
            directory.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=directory) as scratch:
                original = Path(scratch) / "original.mps"
                with gzip.open(path, "rb") as compressed, original.open("wb") as plain:
                    shutil.copyfileobj(compressed, plain)
                read_status = solver.readModel(str(original))
        else:
            read_status = solver.readModel(str(path))
        if read_status == highspy.HighsStatus.kError:
            raise ValueError(f"HiGHS could not read {path.name}")

        with _scheduler_lock:
            solver.resetGlobalScheduler(True)
            started = time.perf_counter()
            try:
                run_status = solver.run()
            finally:
                result["seconds"] = time.perf_counter() - started
        model_status = solver.getModelStatus()
        result["diagnostic"] = solver.modelStatusToString(model_status)
        if run_status == highspy.HighsStatus.kError or model_status.name.endswith("Error"):
            return result

        info = solver.getInfo()
        solution = solver.getSolution()
        feasible = (
            info.valid and solution.value_valid
            and info.primal_solution_status == highspy.SolutionStatus.kSolutionStatusFeasible
        )
        if feasible:
            values = {}
            if len(solution.col_value) != solver.getNumCol():
                raise ValueError("HiGHS returned an incomplete column vector")
            for index, value in enumerate(solution.col_value):
                status, name = solver.getColName(index)
                if status != highspy.HighsStatus.kOk or not name or name in values:
                    raise ValueError(f"Missing or duplicate original MPS column name at index {index}")
                if not math.isfinite(value):
                    raise ValueError(f"HiGHS returned a nonfinite value for {name}")
                values[name] = value
            objective = solver.getObjectiveValue()
            if not math.isfinite(objective):
                raise ValueError("HiGHS returned a nonfinite incumbent objective")
            result.update(values=values, objective=objective)

        statuses = highspy.HighsModelStatus
        if model_status == statuses.kOptimal and not feasible:
            raise ValueError("HiGHS reported optimality without a valid primal solution")
        result["status"] = {
            statuses.kOptimal: "OPTIMAL", statuses.kInfeasible: "INFEASIBLE",
            statuses.kUnbounded: "UNBOUNDED",
            statuses.kUnboundedOrInfeasible: "UNKNOWN",
        }.get(model_status, "FEASIBLE" if feasible else "UNKNOWN")
        if info.valid and info.mip_node_count >= 0 and math.isfinite(info.mip_dual_bound):
            result["bound"] = info.mip_dual_bound
        elif model_status == statuses.kOptimal:
            # HiGHS leaves MIP statistics unset on purely continuous models.
            result["bound"] = result["objective"]
    except (OSError, EOFError, ValueError, RuntimeError) as exc:
        result.update(status="ERROR", diagnostic=str(exc))
    return result
