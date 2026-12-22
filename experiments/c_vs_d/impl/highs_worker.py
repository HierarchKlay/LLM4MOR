"""Isolate HiGHS to permit a hard timeout outside the native search."""
import sys,time,json
from pathlib import Path
from mip_to_cp.mip_baseline import solve_mip
# This is a fresh interpreter. Charge the native import to the input budget
# before solve_mip starts its own clock and computes its remaining time limit.
import highspy
start,budget=map(float,sys.argv[1:3])
path,folder=Path('model.mps').resolve(),Path.cwd()
before=time.monotonic()-start
run=solve_mip(path,folder,seconds=max(0,budget-before),workers=1,seed=0,rel_gap=0.,log_level='detail')
run['highs_started']='time_limit' in run.get('applied_options',{})
run['native_input_seconds']=run.get('input_seconds')
run['adapter_seconds']=before
for key in ['seconds','input_seconds','first_solution_seconds','proof_seconds']:
    if run.get(key) is not None:
        run[key]+=before
for e in run.get('progress',[]):
    e['seconds']+=before
with open('native.json','w') as f:
    json.dump(run,f,allow_nan=False)
