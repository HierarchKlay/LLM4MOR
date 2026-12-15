"""Linux placement for separately spawned benchmark cases, without changing the host."""
import os
from pathlib import Path
import sys


_CPU = Path('/sys/devices/system/cpu')
_PMU = Path('/sys/bus/event_source/devices')


def _allowed():
    if not (sys.platform.startswith('linux') and hasattr(os, 'sched_getaffinity')
            and hasattr(os, 'sched_setaffinity')):
        raise ValueError('--pin-cores requires Linux with CPU affinity support')
    try:
        return os.sched_getaffinity(0)
    except OSError as exc:
        raise ValueError(f'Cannot read CPU affinity: {exc}') from exc


def _read(path, *, optional=False):
    try:
        return path.read_text(encoding='ascii').strip()
    except (OSError, UnicodeError) as exc:
        if optional and isinstance(exc, FileNotFoundError):
            return ''
        raise ValueError(f'Cannot read CPU topology at {path}: {exc}') from exc


def _cpu_list(text):
    """Parse the Linux list format, including noncontiguous IDs such as 0-3,8,10-11."""
    result = set()
    for item in text.split(','):
        lo, sep, hi = item.partition('-')
        if not lo.isdigit() or (sep and (not hi.isdigit() or int(hi) < int(lo))):
            raise ValueError(f'Invalid CPU topology list: {text!r}')
        result.update(range(int(lo), int(hi or lo) + 1))
    return frozenset(result)


def cpu_slots(jobs, workers):
    """Return disjoint slots. Each solver thread gets one different physical core.

    Prefer Intel's hybrid PMU masks, including on machines with SMT switched off.
    Otherwise use available class/capacity metadata and full sibling widths. Only
    IDs in the calling thread's allowed mask may be used, even in a container.
    """
    if any(type(n) is not int or n < 1 for n in (jobs, workers)):
        raise ValueError('CPU placement requires positive integer jobs and workers')
    allowed = _allowed()
    masks = {}
    for name in ('cpu_core', 'cpu_atom'):
        text = _read(_PMU / name / 'cpus', optional=True)
        masks[name] = _cpu_list(text) if text else frozenset()
    if masks['cpu_core'] & masks['cpu_atom']:
        raise ValueError('Conflicting hybrid CPU masks')

    pools = {}
    seen = {}
    for cpu in sorted(allowed):
        base = _CPU / f'cpu{cpu}'
        siblings = _cpu_list(_read(base / 'topology/thread_siblings_list'))
        if cpu not in siblings or any(seen.setdefault(i, siblings) != siblings for i in siblings):
            raise ValueError(f'Inconsistent physical core topology for CPU {cpu}')
        if cpu != min(siblings & allowed):
            continue
        if cpu in masks['cpu_core']:
            kind = (2,)
        elif cpu in masks['cpu_atom']:
            kind = (1,)
        elif masks['cpu_core'] or masks['cpu_atom']:
            raise ValueError(f'Unknown hybrid core type for CPU {cpu}')
        else:
            core_type = _read(base / 'topology/core_type', optional=True)
            capacity = _read(base / 'cpu_capacity', optional=True)
            kind = (0, int(core_type or 0), int(capacity or 0), len(siblings))
        pools.setdefault(kind, []).append(cpu)

    needed = jobs * workers
    for kind in sorted(pools, reverse=True):
        cpus = pools[kind]
        if len(cpus) >= needed:
            return [tuple(cpus[i:i + workers]) for i in range(0, needed, workers)]
    largest = max(map(len, pools.values()), default=0)
    raise ValueError(f'--pin-cores needs {needed} physical cores of one type '
                     f'({jobs} jobs x {workers} workers), at most {largest} available. '
                     'Reduce jobs or workers.')


def bind(cpus):
    """Pin the calling thread before it starts any solver threads or subprocesses."""
    allowed = _allowed()
    requested = set(cpus)
    if (not requested or len(requested) != len(cpus)
            or any(type(i) is not int or i < 0 for i in requested) or not requested <= allowed):
        raise ValueError(f'Invalid or unavailable CPU assignment: {cpus}')
    try:
        os.sched_setaffinity(0, requested)
        actual = os.sched_getaffinity(0)
        if actual != requested:
            # Linux may silently intersect the requested mask with a new cpuset.
            os.sched_setaffinity(0, allowed)
            raise ValueError(f'CPU affinity mismatch: requested {sorted(requested)}, got {sorted(actual)}')
    except OSError as exc:
        raise ValueError(f'Cannot bind to CPUs {sorted(requested)}: {exc}') from exc
