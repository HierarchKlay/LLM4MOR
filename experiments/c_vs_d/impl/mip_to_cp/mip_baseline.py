"""Optional HiGHS baseline on the original MPS, independent of the CP translation."""

import gzip
import math
import tempfile
import threading
import time
from pathlib import Path

from .solver_stats import highs_stats
from .solver_policy import check_optimality, configure_run


# HiGHS uses a process-wide scheduler. A queued run starts its own clock after
# acquiring the lock, and can safely select a different number of threads.
_scheduler_lock = threading.Lock()


class _MipProgress:
    def __init__(self, result, started):
        self.result = result
        self.started = started
        self.last_bound = None
        self.last_incumbent_event = None
        self.last_vector = None

    def record(self, event, incumbent=False):
        output = event.data_out
        entry = {"seconds": time.perf_counter() - self.started}
        bound = output.mip_dual_bound
        if math.isfinite(bound) and bound != self.last_bound:
            entry["bound"] = self.last_bound = bound
        if incumbent and math.isfinite(output.mip_primal_bound):
            entry["objective"] = output.mip_primal_bound
            if self.result["first_solution_seconds"] is None:
                self.result["first_solution_seconds"] = entry["seconds"]
            self.last_incumbent_event = entry
            # The callback vector belongs to HiGHS. Keep only the latest copy
            # to identify the event whose assignment undergoes final checking.
            self.last_vector = output.mip_solution.copy()
        if len(entry) > 1:
            self.result["progress"].append(entry)

    def subscribe(self, solver):
        improving = getattr(solver, "cbMipImprovingSolution", None)
        logging = getattr(solver, "cbMipLogging", None)
        if improving is not None:
            improving.subscribe(lambda event: self.record(event, incumbent=True))
        if logging is not None:
            logging.subscribe(self.record)
        self.result["progress_complete"] = improving is not None

    def finish(self, vector):
        result = self.result
        final = {"seconds": result["seconds"]}
        if result["objective"] is not None:
            event = self.last_incumbent_event
            if event is None or event["objective"] != result["objective"]:
                result["progress_complete"] = False
            if (event is not None and event["objective"] == result["objective"]
                    and len(self.last_vector) == len(vector)
                    and all(a == b for a, b in zip(self.last_vector, vector))):
                event["final_incumbent"] = True
            else:
                final.update(objective=result["objective"], final_incumbent=True)
        if result["bound"] is not None and result["bound"] != self.last_bound:
            final["bound"] = result["bound"]
        if len(final) > 1:
            result["progress"].append(final)


def _read_input(solver, path, directory, deadline):
    if path.suffix.lower() != ".gz":
        return solver.readModel(str(path))
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as scratch:
        original = Path(scratch) / "original.mps"
        with gzip.open(path, "rb") as compressed, original.open("wb") as plain:
            while block := compressed.read(1 << 20):
                if time.perf_counter() >= deadline:
                    return None
                plain.write(block)
        return solver.readModel(str(original)) if time.perf_counter() < deadline else None


def solve_mip(path: Path, directory: Path, *, seconds: float, workers: int, seed: int = 0,
              rel_gap: float = 0.0, log_level: str = 'detail') -> dict:
    """Time input preparation and native solving; leave the original vector for exact verification."""
    result = {
        "backend": "HiGHS", "version": None, "status": "ERROR", "seconds": 0.0,
        "solve_seconds": 0.0, "input_seconds": 0.0, "read_model_seconds": 0.0,
        "objective": None, "bound": None, "values": None, "diagnostic": None,
        "applied_options": {}, "first_solution_seconds": None, "progress": [], "progress_complete": False,
    }
    if not configure_run(result, rel_gap, log_level):
        return result
    try:
        import highspy
    except (ImportError, OSError) as exc:
        result.update(status="UNAVAILABLE", diagnostic=f"Could not load highspy: {exc}")
        return result

    try:
        if not math.isfinite(seconds) or seconds < 0 or type(workers) is not int or workers < 1:
            raise ValueError("seconds must be finite and nonnegative, and workers must be positive")
        if type(seed) is not int or not 0 <= seed <= 2147483647:
            raise ValueError("seed must be an integer between 0 and 2147483647")

        with _scheduler_lock:
            directory = Path(directory).resolve()
            directory.mkdir(parents=True, exist_ok=True)
            logfile = directory / "highs.log"
            # HiGHS opens log_file in append mode. Never mix two attempts.
            logfile.unlink(missing_ok=True)
            started = time.perf_counter()
            deadline = started + seconds
            search_started = None
            try:
                solver = highspy.Highs()
                result["version"] = solver.version()
                solver.resetGlobalScheduler(True)
                progress = _MipProgress(result, started)
                # MIP logging callbacks require output_flag. Suppress console I/O.
                options = {"output_flag": True, "log_to_console": False, "threads": workers,
                           "log_file": str(logfile), "random_seed": seed,
                           "mip_rel_gap": float(rel_gap), "mip_abs_gap": 0.0}

                def apply(name, value):
                    if solver.setOptionValue(name, value) != highspy.HighsStatus.kOk:
                        raise ValueError(f"HiGHS rejected {name}={value}")
                    status, actual = solver.getOptionValue(name)
                    if status != highspy.HighsStatus.kOk or actual != value:
                        raise ValueError(f"HiGHS did not apply {name}={value}")
                    result["applied_options"][name] = actual

                for name, value in options.items():
                    apply(name, value)
                result["solver_log"] = logfile.name
                # These advanced reporting options vary across versions. A
                # missing diagnostic must never relax a required solve option.
                verbose = {}
                if log_level != "standard":
                    verbose.update(mip_report_level=2,
                                   mip_min_logging_interval=0.2 if log_level == "debug" else 1.0)
                if log_level == "debug":
                    verbose["log_dev_level"] = 3
                for name, value in verbose.items():
                    try:
                        apply(name, value)
                    except (ValueError, TypeError, RuntimeError) as exc:
                        result.setdefault("log_warnings", []).append(str(exc))
                for name in ("presolve", "parallel", "mip_feasibility_tolerance", "primal_feasibility_tolerance"):
                    status, actual = solver.getOptionValue(name)
                    if status == highspy.HighsStatus.kOk:
                        result["applied_options"][name] = actual
                progress.subscribe(solver)
                read_start = time.perf_counter()
                read_status = (_read_input(solver, Path(path), Path(directory), deadline)
                               if read_start < deadline else None)
                result["read_model_seconds"] = time.perf_counter() - read_start
                if read_status == highspy.HighsStatus.kError:
                    raise ValueError(f"HiGHS could not read {Path(path).name}")
                remaining = deadline - time.perf_counter()
                if read_status is None or remaining <= 0:
                    result.update(status="UNKNOWN", diagnostic="Wall time limit reached before HiGHS search")
                    return result
                apply("time_limit", remaining)
                search_started = time.perf_counter()
                run_status = solver.run()
            finally:
                ended = time.perf_counter()
                result["seconds"] = ended - started
                result["input_seconds"] = (search_started if search_started is not None else ended) - started
                if search_started is not None:
                    result["solve_seconds"] = ended - search_started
                    # The native options dump includes untouched defaults.
                    # Internal reporting switches may only appear in
                    # applied_options. Keep disk writes outside the engine time.
                    try:
                        snapshot = directory / "highs.options"
                        if solver.writeOptions(str(snapshot)) == highspy.HighsStatus.kOk:
                            result["solver_options_file"] = snapshot.name
                        else:
                            result.setdefault("log_warnings", []).append("Could not export highs.options")
                    except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
                        result.setdefault("log_warnings", []).append(str(exc))
                if "log_file" in result["applied_options"]:
                    solver.setOptionValue("log_file", "")

        model_status = solver.getModelStatus()
        result["solver_status"] = model_status.name
        result["diagnostic"] = solver.modelStatusToString(model_status)
        if run_status == highspy.HighsStatus.kError or model_status.name.endswith("Error"):
            return result

        info = solver.getInfo()
        result["solver_stats"] = highs_stats(info, solver)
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
        if result["status"] in ("OPTIMAL", "FEASIBLE", "UNKNOWN"):
            if info.valid and info.mip_node_count >= 0 and math.isfinite(info.mip_dual_bound):
                result["bound"] = info.mip_dual_bound
            elif model_status == statuses.kOptimal and not rel_gap:
                # HiGHS leaves MIP statistics unset on purely continuous models.
                result["bound"] = result["objective"]
        check_optimality(result, rel_gap)
        progress.finish(solution.col_value if feasible else ())
    except (OSError, EOFError, ValueError, RuntimeError, OverflowError) as exc:
        result.update(status="ERROR", diagnostic=str(exc))
    return result
