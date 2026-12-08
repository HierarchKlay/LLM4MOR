"""Write a MIPLIB SOL file and check it against the original MPS."""

from __future__ import annotations

import os
import re
import subprocess
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import zip_longest
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterable


def _sol_number(value: Fraction, *, exact: bool) -> str:
    value = Fraction(value)
    if value.denominator == 1:
        integer = str(value.numerator)
        if len(integer) < 32:
            return integer

    # MIPLIB 1.0.4 reads decimal/scientific notation, asserts a token length
    # below 32 bytes, and expands the exponent into a 1024-byte buffer.
    with localcontext() as context:
        for precision in range(31, 19, -1):
            context.prec = precision
            decimal = (Decimal(value.numerator) / Decimal(value.denominator)).normalize()
            if abs(decimal.adjusted()) > 950:
                raise ValueError("Magnitude exceeds the official checker's numeric buffer")
            candidates = (str(decimal), format(decimal, "f"))
            token = min(candidates, key=len)
            if len(token) < 32 and (not exact or Fraction(token) == value):
                return token
    raise ValueError(f"Cannot represent value exactly in MIPLIB SOL format: {value}")


def write_miplib_solution(
    sol: Path,
    names: Iterable[str],
    values: Iterable[Fraction],
    objective: Fraction,
) -> None:
    """Write exact original variable values and a high-precision objective."""
    sol = Path(sol)
    sol.parent.mkdir(parents=True, exist_ok=True)
    missing = object()
    out = NamedTemporaryFile("w", encoding="utf-8", dir=sol.parent, delete=False)
    temporary = Path(out.name)
    try:
        with out:
            out.write(f"=obj= {_sol_number(objective, exact=False)}\n")
            seen = set()
            for name, value in zip_longest(names, values, fillvalue=missing):
                if name is missing or value is missing:
                    raise ValueError("Original variable names and values have different lengths")
                if (not isinstance(name, str) or not name or any(char.isspace() for char in name)
                        or "\x00" in name or name in {"=obj=", "=infeas="}):
                    raise ValueError(f"Invalid MIPLIB SOL variable name: {name!r}")
                if name in seen:
                    raise ValueError(f"Duplicate original variable: {name}")
                seen.add(name)
                line = f"{name} {_sol_number(value, exact=True)}\n"
                if len(line.encode("utf-8")) >= 1024:
                    raise ValueError(f"Variable assignment exceeds MIPLIB's SOL line limit: {name}")
                out.write(line)
        temporary.replace(sol)
    finally:
        temporary.unlink(missing_ok=True)


_VERDICT = re.compile(r"^Check SOL: Integrality ([01]) Constraints ([01]) Objective ([01])$", re.M)


def check_original(executable: str, mps: Path, sol: Path, directory: Path) -> dict:
    """Run the official checker and retain its output, including a rejected verdict."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / "checker.log"
    program = os.fspath(executable)
    if os.path.dirname(program):
        program = str(Path(program).resolve())
    returncode = None
    accepted = False
    try:
        result = subprocess.run(
            [program, str(Path(mps).resolve()), str(Path(sol).resolve())],
            cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", check=False,
        )
        transcript = result.stdout
        returncode = result.returncode
        verdicts = _VERDICT.findall(transcript)
        if returncode != 0:
            diagnostic = f"Official checker exited with status {returncode}"
        elif len(verdicts) != 1:
            diagnostic = "Official checker did not report one unambiguous Check SOL verdict"
        elif re.search(r"^Encountered [1-9]\d* unexpected variables$", transcript, re.M):
            diagnostic = "Solution contains variables absent from the original MPS"
        else:
            failed = [field for field, flag in zip(
                ("integrality", "constraints", "objective"), verdicts[0]) if flag == "0"]
            accepted = not failed
            diagnostic = "Accepted by official checker" if accepted else "Failed " + ", ".join(failed)
    except OSError as error:
        diagnostic = f"Could not run official checker: {error}"
        transcript = diagnostic + "\n"
    log_path.write_text(transcript, encoding="utf-8")
    return {"accepted": accepted, "diagnostic": diagnostic, "transcript": transcript,
            "log_path": str(log_path), "returncode": returncode}
