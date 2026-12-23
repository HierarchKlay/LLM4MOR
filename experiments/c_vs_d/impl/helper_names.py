"""Check local MiniZinc declarations, leaving linearity to the FlatZinc writer."""
from functools import lru_cache
import os
from pathlib import Path
import re

from mip_to_cp.generate import _MZN_TOKENS

# Keep the adapter's primitive names protected even without an installed stdlib.
# MiniZinc permits some builtin overrides without a warning. Once flattened,
# an override's effect cannot reliably be distinguished from a missing row.
_CORE = frozenset("""
int_lin_le int_lin_eq int_lin_ge float_lin_le float_lin_eq float_lin_ge
bool_lin_eq bool_lin_le bool2int int2float int_eq bool_eq float_eq int_le
float_le bool_le int_lt bool_lt int_ge float_ge int_gt int_plus float_plus
int_times float_times bool_not bool_ne bool_clause array_bool_and array_bool_or
bool_and bool_or int_ne int_div int_mod int_abs int_min int_max int_pow set_in
sum product forall exists min max abs count card index_set array1d array2d
length lin_exp var_dom dom lb ub fix is_fixed if_then_else
""".split())
_DECL = re.compile(r"(?m)^[ \t]*(?:(?:predicate|test)\b|function\b[^;:]*:)\s*([A-Za-z_]\w*)")


@lru_cache(maxsize=4)
def _reserved(stdlib):
    if not stdlib:
        return _CORE
    std = Path(stdlib) / "std"
    names = set(_CORE)
    # Only the default libraries are loaded. Optional globals are not imports.
    for pattern in ("flatzinc_builtins.mzn", "stdlib.mzn", "stdlib/*.mzn",
                    "redefinitions*.mzn", "output.mzn", "output/*.mzn"):
        for file in std.glob(pattern):
            try:
                text = file.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            names.update(_DECL.findall(re.sub(r"/\*.*?\*/|%[^\n]*", "", text, flags=re.S)))
    return frozenset(names)


def check_helpers(source):
    """Run after the source guard has excluded strings and quoted identifiers."""
    tokens = (m for m in _MZN_TOKENS.finditer(source) if m.lastgroup != "comment")
    seen = set()
    for start in tokens:
        kind = start[0]
        if kind not in ("predicate", "function", "test"):
            continue
        seen.add(kind)
        line = source.count("\n", 0, start.start()) + 1
        prefix = f"D helper: model.mzn:{line} "
        # Skip nested record fields, tuple types and index expressions in
        # return types. Only a top-level '=' starts the actual definition.
        depth = 0
        need_name = kind != "function"
        name = None
        for token in tokens:
            word = token[0]
            if need_name:
                if token.lastgroup != "name":
                    raise ValueError(prefix + "expected a helper name.")
                name = word
                if name in _reserved(os.environ.get("MZN_STDLIB_DIR")):
                    raise ValueError(prefix + f"cannot redefine builtin {name}. Use a fresh name.")
                need_name = False
            elif word in ("(", "[", "{"):
                depth += 1
            elif word in (")", "]", "}"):
                depth -= 1
            elif depth == 0:
                if word == ":" and name is None:
                    need_name = True
                elif word == "=" and name is not None:
                    first = next(tokens, None)
                    if first is None or first[0] == ";":
                        raise ValueError(prefix + "empty helper body.")
                    break
                elif word == ";":
                    raise ValueError(prefix + "a helper needs an explicit body after '='.")
        else:
            raise ValueError(prefix + "incomplete helper definition.")
    return [kind for kind in ("predicate", "function") if kind in seen]
