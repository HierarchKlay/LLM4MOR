"""Bounded, process-isolated batch scheduling and process-tree cancellation."""
import multiprocessing
import os
from pathlib import Path
import signal
import subprocess
import threading
from multiprocessing.connection import wait


def _stop_tree(process):
    """The MiniZinc driver may own its own session, separate from the CLI."""
    running = process.is_alive() if hasattr(process, 'is_alive') else process.poll() is None
    if not running:
        return
    if os.name == 'nt':
        subprocess.run(['taskkill', '/F', '/T', '/PID', str(process.pid)], capture_output=True)
        return
    # Freeze the CLI and every child before looking up the next generation.
    # No new solver can start between enumeration and termination.
    children = []
    pending = [process.pid]
    try:
        while pending:
            pid = pending.pop()
            try:
                os.kill(pid, signal.SIGSTOP)
            except ProcessLookupError:
                continue
            children.append(pid)
            child_lists = list(Path(f'/proc/{pid}/task').glob('*/children'))
            if child_lists:
                for child_list in child_lists:
                    try:
                        pending.extend(map(int, child_list.read_text().split()))
                    except FileNotFoundError:
                        continue
            else:
                ps = subprocess.run(['ps', '-Ao', 'pid=,ppid='], text=True, capture_output=True)
                for line in ps.stdout.splitlines():
                    child, parent = line.split()
                    if int(parent) == pid:
                        pending.append(int(child))
    finally:
        for pid in reversed(children):
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _worker(sender, task):
    # Keep running until the parent can stop the whole tree, including drivers
    # that detached into their own sessions. Children inherit the CLI log pipe.
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    from .__main__ import _batch_case
    with sender:
        sender.send(_batch_case(*task))


def parallel_cases(tasks, jobs):
    """Yield (selection index, result) on completion, with a fresh process per MPS.

    Spawn avoids sharing HiGHS' global scheduler and unsafe native thread state.
    Each child sends only one compact summary. The parent alone owns batch.json.
    """
    context = multiprocessing.get_context('spawn')
    pending = iter(enumerate(tasks))
    active = {}
    handlers = {}
    interrupted = False

    def interrupt(*_):
        # Defer cancellation until a newly started child has been registered.
        nonlocal interrupted
        interrupted = True

    try:
        if threading.current_thread() is threading.main_thread():
            for sig in (signal.SIGINT, signal.SIGTERM):
                handlers[sig] = signal.signal(sig, interrupt)
        while True:
            while len(active) < jobs and not interrupted:
                item = next(pending, None)
                if item is None:
                    break
                index, task = item
                receiver, sender = context.Pipe(duplex=False)
                process = context.Process(target=_worker, args=(sender, task))
                try:
                    process.start()
                except BaseException:
                    receiver.close()
                    raise
                finally:
                    sender.close()
                active[receiver] = (process, index, task[0])
            if interrupted:
                raise KeyboardInterrupt
            if not active:
                break
            for receiver in wait(active, timeout=.2):
                process, index, row = active[receiver]
                try:
                    result = receiver.recv()
                except (EOFError, OSError):
                    # A crashed or externally killed worker must not poison
                    # the other channels or abort the remaining cases.
                    result = None
                process.join()
                receiver.close()
                del active[receiver]
                if result is None or process.exitcode:
                    result = dict(instance=row['instance'], tier=row['tier'], subtier=row['subtier'],
                                  status='ERROR', diagnostic=f'Case worker exited with code {process.exitcode}')
                process.close()
                yield index, result
    finally:
        for receiver, (process, _, _) in active.items():
            receiver.close()
            _stop_tree(process)
            process.join()
            process.close()
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
