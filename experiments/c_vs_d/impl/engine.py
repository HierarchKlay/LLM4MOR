"""Historical D and independent C/D workers for new cases. References are post-run only."""
import json, sys, os, subprocess, re, gzip, hashlib, signal, threading
from contextlib import contextmanager
from pathlib import Path
from fractions import Fraction
from time import monotonic as clock
from llm_client import LLMClient, LLMRequestError
from mip_to_cp.shared import verify_run, compare, save_json
from mip_to_cp.sampling import indexed_evidence, evidence_stats
from mip_to_cp.catalog import catalog_rows
from mip_to_cp.protocol import file_hash
from mip_to_cp.generate import generate, _visible_model, preview_input, _MZN_TOKENS
from mip_to_cp.lookup import lookup
from mip_to_cp.mps import read_mps
from mip_to_cp.reference import compare_reference
from mip_to_cp.performance import annotate_performance, _admissible
from mip_to_cp.cp_adapter import CP_PROMPT, CP_HINT, cp_guard, solve_cp_trial
from dlinear import build, UnsupportedPrimitive
from helper_names import check_helpers

HERE = Path(__file__).resolve().parent
CASES = json.loads((HERE/'cases.json').read_text())
BY_NAME = {c['instance']: c for c in CASES}
if not CASES or len(BY_NAME)!=len(CASES) or any(
        not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*',name) for name in BY_NAME):
    raise ValueError('清单含无效或重复的算例名')
for case in CASES:
    for group in ('A','C'):
        old=case[group]
        perf=old['performance']
        if (perf['limit_seconds']!=300 or [p['seconds'] for p in perf['checkpoints']]!=[60,300]
                or perf['sense']!=case['matrix']['sense'] or old.get('inherited_from')
                or not _admissible(old)):
            raise ValueError('历史结果不符合配对协议，请核对清单')
PROMPT = (HERE/'mip_prompt.txt').read_text()
REVISION = 'C-D-2.1'
POLICY = dict(primary_pair='C_D', cohort_sha256=file_hash(HERE/'cases.json'), seconds=300, workers=1, jobs=1, seed=0, rel_gap=0, abs_gap=0,
              clock='engine_input_wall', log_level='detail', llm_timeout=180, llm_retries=3,
              max_repairs=1, matrix_context='summary', max_queries_per_attempt=4,
              prompt_sha256=file_hash(HERE/'mip_prompt.txt'), historical_routing='fixed',
              historical_feedback=False, adapter=REVISION, compiler='MiniZinc -O0 / linear FlatZinc JSON')
# These exact campaign profiles are readable. All new D requests, including
# retries in an earlier campaign, use the prompt and adapter in this release.
LEGACY_POLICY = dict(POLICY,adapter='C-D-2.0',prompt_sha256=file_hash(HERE/'mip_prompt_v2.txt'))
GUARD_POLICY = dict(POLICY,adapter='C-D-2.0',
                    prompt_sha256='09425fe57da99547bae1e893fd207c3e3ae5c929484e5925bf93082d0f8584d8')
D_VALIDATION='flat_zinc_v1'

def system_prompt(group):
    return CP_PROMPT if group=='C' else PROMPT

def emit(s):
    print(s, flush=True)

def safe_env():
    return {k:v for k,v in os.environ.items() if k in
            ('PATH','LANG','LC_ALL','MZN_STDLIB_DIR','TMPDIR','LD_LIBRARY_PATH','OPENBLAS_NUM_THREADS','OMP_NUM_THREADS')}

def get_evidence(name, index, path, extended):
    if not index:
        return {}
    row=next((r for r in catalog_rows(index,'collection') if r['instance']==name),None)
    return indexed_evidence(row, path, extended=extended) if row else {}

def input_stats(target, summary, evidence, extended=False):
    task=preview_input(target,summary,evidence,extended=extended)
    def digest(obj):
        return hashlib.sha256(json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    stats=evidence_stats(evidence,extended=extended)
    stats.update(context='extended' if extended else 'matched',
                 summary_sha256=digest(task['summary']), main_sha256=file_hash(target/'model.mzn'),
                 first_task_sha256=digest(task), data_bytes=task['instance_data'].get('bytes'),
                 data_coverage=task['instance_data'].get('coverage'),
                 task_chars=len(json.dumps(task,ensure_ascii=False)))
    return task,stats

def prepare_input(source,case,target):
    model=read_mps(source)
    summary=model.describe()
    model.write_linear(target)
    if file_hash(target/'instance.dzn')!=case['dzn_sha256']:
        raise RuntimeError('DZN 指纹与历史记录不一致，停止本例。')
    return model,summary

LEGACY_GUARD_REASON='Use only declarative linear constraints. No files, output, search directives or user functions.'
_BLOCKED=frozenset(('include output annotation file_path trace read_int read_ints '
    'read_string read_float read_bool read_line read_data read_file write_file abort assert '
    'warm_start seq_search int_search float_search').split())

class GuardViolation(ValueError):
    """Only the matched reserved word and its coordinates may enter feedback."""
    def __init__(self,word,line,column):
        self.issue=dict(keyword=word,line=line,column=column)
        if word in ('predicate','function'):
            super().__init__(f'旧版在候选第 {line} 行第 {column} 列拦截了 {word}，当时未启动 HiGHS。新版允许该声明，仍须展平并验证能否完整转换为线性 MIP。')
            return
        if word=='assert':
            tip='用固定参数的布尔表达式内联检查结构，条件不满足时保留原约束。'
        elif word in ('annotation','warm_start','seq_search','int_search','float_search'):
            tip='去掉搜索指令和注解，保留原始 solve 语句。'
        else:
            tip='仅保留声明和线性约束，移除输入输出、外部文件和调试操作。'
        super().__init__(f'候选模型第 {line} 行第 {column} 列命中禁用词 {word}。本轮在编译前被拦截，未启动 HiGHS。'+tip)

    def feedback(self):
        word=self.issue['keyword']
        where='model.mzn:{line}.{column}'.format(**self.issue)
        return (f'D guard: {word} is forbidden at {where}. '
                'Local predicate and function definitions with bodies are allowed. '
                'Retain the original rows if a structural check fails. Do not use assert, trace, '
                'output, includes, file access, annotations or search directives. '
                'Keep the canonical declarations through x, objective and solve. Return the complete linear model.')

def guard_violation(source,*,historical=False):
    blocked=_BLOCKED | {'predicate','function'} if historical else _BLOCKED
    for m in _MZN_TOKENS.finditer(source):
        if m.lastgroup=='name' and m[0] in blocked:
            return GuardViolation(m[0],source.count('\n',0,m.start())+1,
                                  m.start()-source.rfind('\n',0,m.start()))
    return None

def guard(canonical, source, *, helpers=None):
    head=canonical.split('constraint forall',1)[0]
    tail=canonical[canonical.index('var int: objective'):]
    visible=_visible_model(source)
    if not visible.startswith(_visible_model(head)) or not visible.endswith(_visible_model(tail)):
        raise ValueError('Copy all canonical declarations through x and the final objective and solve statements verbatim. Edit only the middle region.')
    if any(m.lastgroup in ('string','quoted') for m in _MZN_TOKENS.finditer(source)):
        raise ValueError('Use only linear model text. No strings, quoted identifiers or external files.')
    issue=guard_violation(source)
    if issue:
        raise issue
    if visible.count(': :')!=_visible_model(canonical).count(': :'):
        raise ValueError('Use only the original annotations. Leave the x projection and solve item unchanged.')
    found=check_helpers(source)
    if helpers is not None:
        helpers.extend(found)
    return visible != _visible_model(canonical)

class ExportTimeout(TimeoutError):
    pass

@contextmanager
def export_deadline(deadline):
    """Interrupt JSON decoding and MPS emission in the isolated Linux worker."""
    def expire(*_):
        raise ExportTimeout()

    left=deadline-clock()
    if left<=0:
        raise ExportTimeout()
    # Embedded callers may own SIGALRM. Never steal their timer. The normal
    # worker is single-threaded with no other timer and always takes this path.
    armed=(hasattr(signal,'setitimer') and threading.current_thread() is threading.main_thread()
           and not signal.getitimer(signal.ITIMER_REAL)[0])
    if armed:
        previous=signal.signal(signal.SIGALRM,expire)
    try:
        if armed:
            signal.setitimer(signal.ITIMER_REAL,left)
        yield
        if clock()>=deadline:
            raise ExportTimeout()
    finally:
        if armed:
            signal.setitimer(signal.ITIMER_REAL,0)
            signal.signal(signal.SIGALRM,previous)

def repair_hint(reason, group='D'):
    """Send fixed hints and model coordinates only. Native logs stay local."""
    if group=='D' and reason.startswith('D helper:'):
        return ('Use fresh names for all local predicates and functions. Supply a full body after =. '
                'Do not redefine any MiniZinc or FlatZinc built-in.')
    if reason.startswith('MiniZinc compilation failed'):
        where=re.search(r'\bmodel\.mzn:(\d{1,6})(?:\.(\d{1,6}))?',reason)
        position=' near model.mzn:'+where[1]+('.'+where[2] if where[2] else '') if where else ''
        category=next((k for k in ('syntax error','type error','evaluation error','arithmetic error',
                                    'undefined identifier','array index out of bounds')
                       if k in reason.lower()),'compilation error')
        return f'MiniZinc {category}{position}. Check declarations, syntax, types and array indices.'
    if group=='C' and reason.startswith(('CP guard:', 'MiniZinc', 'Unsupported MiniZinc',
            'Expected a public', 'Expected a scalar', 'The solve', 'Expected one',
            'Expected objective', 'Generated MiniZinc', 'CP-SAT', 'Expected an integer solution')):
        return CP_HINT
    for prefixes,hint in (
        (('original row ','invalid integer value','Failed Integrality','Invalid projection'),
         'The projected x failed original feasibility or integrality checks. Restore all original bounds and row sides.'),
        (('Mapped objective','Nonintegral DZN'), 'Restore the exact original x projection and objective.'),
        (('Unsupported non-linear','Unsupported variable','Unsafe or unsupported','Nonzero coefficient',
          'Malformed or unsupported','No recoverable','No columns','FlatZinc','Expected an integer'),
         'Use only supported linear rows, safe coefficients and a recoverable original x array.'),
        (('展平阶段','Invalid result'), 'Flattening detected an inconsistency. Check every added constraint.'),
        (('Copy all','Use only','MiniZinc','Unsupported MiniZinc','Expected a public','Expected a scalar',
          'The solve','Expected one','Expected objective','Generated MiniZinc'),
         'Keep all canonical declarations through x and the objective and solve items. No includes, strings or custom output.'),
        (('Invalid lookup','Lookup','No more','Source','Use a source','Invalid source'),
         'Use only the documented query schema and budget, or return the candidate directly.'),
        (('Return exactly','Expected','Duplicate field','Specify kind','Invalid','Extra data','Unterminated','Expecting'),
         'Return valid JSON with exactly four nonempty strings: kind, mapping, justification and model.'),
    ):
        if reason.startswith(prefixes):
            return hint
    if group=='C':
        return 'The candidate failed validation. Recheck the CP model, x projection and response format.'
    return 'The candidate failed validation. Recheck the full linear model, projection and response format.'

def flat_feedback(run):
    # Never include arbitrary user-defined names, paths or compiler output.
    op=run.get('flat_primitive')
    if op in ('int_times','float_times'):
        return (f'FlatZinc {op} multiplies two decision variables. Use an exact linear formulation '
                'with justified bounds, or restore the original rows. Products by constants are allowed.')
    return ('The flattened model cannot be fully exported to linear MIP. Keep the original x projection. '
            'Replace unsupported relations with equivalent linear constraints using safe coefficients. '
            'Predicates and functions are allowed when their expansions are MIP representable.')

def check_reference(run, case, model, budget, group='D'):
    # Post-run only, never use A/C to retry or pick a candidate.
    bases={k:case[k] for k in ('A','C') if k in case}
    conflict=compare(run,bases,model.sense)
    ref=case.get('reference') or {}
    run['reference_comparison']=compare_reference(run,ref,model.sense)
    if ref.get('status') in ('opt','best') and run.get('original_bound') is not None:
        target=Fraction(ref['objective'])
        delta=Fraction(run['original_bound'])-target
        if (delta if model.sense=='min' else -delta)>max(Fraction(1,10000),abs(target)/1000000):
            conflict=conflict or 'The candidate bound excludes a published feasible objective.'
    if run['status']=='UNBOUNDED':
        conflict='Unexpected unbounded model on a finite original domain'
    if conflict:
        run['contradiction']=conflict
    annotate_performance(run,objective_scale=model.objective_scale,objective_reduction=model.objective_reduction,
        limit_seconds=budget,checkpoints=[60],sense=model.sense)
    started='cp_started' if group=='C' else 'highs_started'
    run['valid']=_admissible(run) and bool(run.get(started)) and not run.get('watchdog')
    if not run['valid']:
        run['failure_reason']=(run.get('verification_error') or conflict or
            (run['reference_comparison']['reason'] if run['reference_comparison']['status']=='CONTRADICTION' else None)
            or run.get('diagnostic') or ('No valid CP-SAT result' if group=='C' else 'No valid HiGHS result'))
    run['bound_scope']='candidate_model_in_original_units'

def solve_trial(model, source, folder, budget):
    start=clock()
    mz=os.environ['MIPCP_MINIZINC']
    command=[mz,'--solver',str(HERE/'linear.msc'),'-c','-O0','--output-mode','json',
             '--fzn-format','json','--fzn','flat.fzn.json','--ozn','flat.ozn','model.mzn','instance.dzn']
    result=dict(status='UNKNOWN',verification='NO_SOLUTION',highs_started=False,valid=False,
                seconds=None,solve_seconds=None,progress=[],objective=None,bound=None)
    def exhausted(reason):
        result.update(seconds=clock()-start,diagnostic=reason,verification='NO_SOLUTION',watchdog=True)
        return result
    def worker_failure(reason):
        result.update(status='ERROR',seconds=clock()-start,diagnostic=reason,infrastructure_error=True)
        return result
    emit('MiniZinc 展平')
    log=folder/'compile.log'
    fzn=folder/'flat.fzn.json'
    try:
        with log.open('wb') as f:
            try:
                proc=subprocess.run(command,cwd=folder,stdout=f,stderr=f,timeout=budget,env=safe_env(),stdin=subprocess.DEVNULL)
            except subprocess.TimeoutExpired:
                return exhausted('Compilation reached time limit before a MIP was available')
        result['flatten_seconds']=clock()-start
        if proc.returncode or not fzn.is_file():
            if proc.returncode<0:
                return worker_failure(f'MiniZinc terminated by signal {-proc.returncode}. See compile.log')
            msg=log.read_text(errors='replace')[-2600:].replace(str(folder),'[case]').replace(str(HERE),'[tool]')
            result.update(status='ERROR',seconds=clock()-start,failure_stage='minizinc',
                          diagnostic=f'MiniZinc compilation failed ({proc.returncode}) {msg}')
            return result
        emit('检查 FlatZinc 能否完整转换为线性 MIP 并导出 MPS')
        begin=clock()
        try:
            with export_deadline(start+budget):
                with fzn.open() as f:
                    doc=json.load(f)
                if not isinstance(doc,dict) or not isinstance(doc.get('solve',{}),dict):
                    raise ValueError('Invalid FlatZinc JSON document')
                if doc.get('solve',{}).get('method')=='satisfy' and 'model inconsistency detected' in log.read_text(errors='replace').lower():
                    result.update(status='COMPILE_INFEASIBLE',seconds=clock()-start,
                        diagnostic='展平阶段检出矛盾，未调用 HiGHS。请复核改写的保真性。')
                    return result
                out=folder/'model.mps'
                stats=build(doc, model, out, ozn_path=folder/'flat.ozn')
                del doc
                projection=stats.pop('projection')
                result.update(compiled=stats,export_seconds=clock()-begin)
        except ExportTimeout:
            result['export_seconds']=clock()-begin
            return exhausted('FlatZinc decoding or MPS export exceeded the remaining time budget')
        except (ValueError,OverflowError) as exc:
            if isinstance(exc,UnsupportedPrimitive):
                result.update(flat_primitive=exc.primitive,flat_constraint=exc.number)
                detail=f'第 {exc.number} 条约束含不支持的原语 {exc.primitive}。'
            else:
                detail=str(exc)[:1200]+'。'
            result.update(status='ERROR',failure_stage='flat_zinc',export_seconds=clock()-begin,
                          seconds=clock()-start,diagnostic='FlatZinc 无法完整转换为线性 MIP。'+detail+'未启动 HiGHS。')
            return result
    finally:
        fzn.unlink(missing_ok=True)
        (folder/'flat.ozn').unlink(missing_ok=True)
    left=budget-(clock()-start)
    if left<=0:
        return exhausted('Input preparation exceeded budget before HiGHS')
    emit('HiGHS 求解')
    with (folder/'worker.log').open('wb') as log:
        try:
            proc=subprocess.run([sys.executable,'-EsB',str(HERE/'highs_worker.py'),str(start),str(budget)],
                cwd=folder,stdin=subprocess.DEVNULL,stdout=log,stderr=log,timeout=left+30,env=safe_env())
        except subprocess.TimeoutExpired:
            return exhausted('HiGHS watchdog interrupted the attempt after 30 s grace. No final snapshot.')
    raw=folder/'native.json'
    if proc.returncode or not raw.is_file():
        return worker_failure(f'HiGHS worker exited with {proc.returncode}. See worker.log')
    try:
        native=json.loads(raw.read_text())
    except ValueError:
        return worker_failure('HiGHS worker produced invalid JSON. See worker.log')
    if not isinstance(native,dict) or not {'status','seconds','highs_started'}<=native.keys():
        return worker_failure('HiGHS worker produced an incomplete report. See worker.log')
    result.update(native)
    raw.unlink()
    vec=result.pop('values',None)
    result['mps_sha256']=file_hash(out)
    with gzip.open(folder/'projection.json.gz','wt',encoding='utf-8',compresslevel=1) as f:
        json.dump(projection,f,separators=(',',':'))
    result['model_sha256']=file_hash(folder/'model.mzn')
    if vec is not None:
        try:
            x=[vec[j] if isinstance(j,str) else j for j in projection]
            if any(abs(v-round(v))>1e-5 for v in x):
                raise ValueError('Projected solution is not integral')
            result['values']=[round(v) for v in x]
            value=result['objective']
            if value is None or abs(value-round(value))>1e-5:
                raise ValueError('Nonintegral DZN objective from HiGHS')
            result.update(raw_solver_objective=value,objective=round(value))
        except (KeyError,ValueError,TypeError) as exc:
            result.pop('values',None)
            result.update(verification='FAIL',verification_error=f'Invalid projection: {exc}')
            return result
    emit('回验原始变量、约束和目标')
    verify_run(result,model,source,folder,os.environ['MIPLIB_SOLCHECKER'])
    checker=result.get('official_checker')
    if checker and checker.get('returncode')!=0:
        result.update(status='ERROR',infrastructure_error=True)
    return result

def run_case(source,case,work,group,client,evidence,budget=300,*,extended=False,manual=False,expected_input=None,
             recheck=None):
    if group not in ('C','D','D0'):
        raise ValueError('Invalid group')
    cp=group=='C'
    prompt=system_prompt(group)
    if recheck and (group!='D' or client is not None):
        raise ValueError('只能在无 API 的 D 任务中复检')
    if manual or cp:
        # A separate caller may already have populated another group's results.
        # Keep references for the final check only, and never compare this trial to a sibling.
        case={k:v for k,v in case.items() if k not in ('A','C','D','D0')}
    t0=clock()
    target=work/'input'
    model,summary=prepare_input(source,case,target)
    original=(target/'model.mzn').read_text()
    if recheck:
        stats=recheck['sampling']
        if (stats['main_sha256']!=file_hash(target/'model.mzn')
                or stats['context']!=('extended' if extended else 'matched')):
            raise ValueError('复检的规范模型或取材方式与原提交不一致')
    else:
        _,stats=input_stats(target,summary,evidence,extended)
    if expected_input and any(stats.get(k)!=v for k,v in expected_input.items()):
        raise ValueError('本次取材与已完成组不同。请恢复批次原有的索引和附件后重试，或新建批次。未请求模型。')
    count=stats['files']
    protocol={**POLICY,'seconds':budget,'context':stats['context']}
    if group=='D':
        protocol.update(d_validation=D_VALIDATION)
    if recheck:
        protocol.update(prompt_sha256=recheck['prompt_sha256'],generation='saved_candidate')
    if manual or cp:
        protocol.update(cohort='manual',cohort_sha256=None,historical_routing='disabled')
    if cp:
        protocol.update(adapter='C-D-2.0',prompt_sha256=hashlib.sha256(prompt.encode()).hexdigest(),
                        compiler='MiniZinc / OR-Tools CP-SAT 9.15',cp_search='free',
                        guidance='public-r2 K01-K12')
    own=dict(instance=case['instance'],group=group,protocol=protocol,
        source_sha256=file_hash(source),dzn_sha256=case['dzn_sha256'],sampling=stats,
        preparation_seconds=clock()-t0,attempts=[],evidence_count=count,
        history_evidence_count=case.get('evidence_count'),evidence_count_matches=count==case.get('evidence_count'),
        llm_model=getattr(client,'model',None),wire=getattr(client,'wire_api',None))
    if recheck:
        own.update(llm_model=recheck['model'],wire=recheck['wire'],recheck=recheck['origin'],
                   attempts=recheck['prior_attempts'])
    attempts=own['attempts']
    feedback=None
    max_attempts=len(attempts)+1 if recheck else 1+(POLICY['max_repairs'] if group!='D0' else 0)
    for n in range(len(attempts)+1,max_attempts+1):
        folder=work/f'trial-{n}'
        folder.mkdir()
        meta={}
        run=dict(status='ERROR',verification='NO_SOLUTION',valid=False,seconds=None,solve_seconds=None)
        gen=0.0
        changed=None
        reason=None
        violation=None
        begin=clock()
        try:
            if recheck:
                emit(f'复检第 {n} 轮原始候选，不调用 LLM')
                meta=recheck['claim']
                gen=recheck['generation_seconds']
                (target/'model.mzn').write_text(recheck['text'],encoding='utf-8')
            elif group!='D0':
                if client is None:
                    raise RuntimeError('模型未配置')
                emit(f'第 {n} 轮 '+('CP ' if cp else 'MIP ')+('重构' if n==1 else '修复'))
                try:
                    meta=generate(target,client=client,summary=summary,evidence=evidence,feedback=feedback,
                                lookup=lambda q:lookup(model,q),system_prompt=prompt,extended=extended)
                finally:
                    gen=clock()-begin
            else:
                meta=dict(kind='identity',mapping='Original x',justification='Compiler control')
            text=(target/'model.mzn').read_text()
            if cp:
                changed=cp_guard(original,text)
            else:
                meta['helpers']=[]
                changed=guard(original,text,helpers=meta['helpers'])
            (folder/'model.mzn').write_text(text)
            os.link(target/'instance.dzn',folder/'instance.dzn')
            if cp:
                emit('MiniZinc 展平、CP-SAT 求解与原模型回验')
                run=solve_cp_trial(model,source,folder,budget)
            else:
                run=solve_trial(model,source,folder,budget)
            if not run.get('infrastructure_error') and (
                    run.get('verification')=='FAIL' or run['status'] in ('ERROR','COMPILE_INFEASIBLE')):
                reason=run.get('verification_error') or run.get('diagnostic') or 'Invalid result'
        except LLMRequestError as exc:
            run.update(diagnostic=f'API 请求失败 ({exc.category})',api_error=True)
        except OSError as exc:
            run.update(diagnostic=f'Local I/O or process failure ({type(exc).__name__}, errno={exc.errno})',
                       infrastructure_error=True,seconds=None if changed is None else max(0.,clock()-begin-gen))
        except GuardViolation as exc:
            violation=exc
            reason=str(exc)
            run.update(diagnostic=reason,guard_issue=exc.issue,highs_started=False,failure_stage='source')
        except (ValueError,OverflowError) as exc:
            run.update(diagnostic=str(exc)[:3000],seconds=None if changed is None else max(0.,clock()-begin-(0 if recheck else gen)))
            if not cp and changed is None and 'helpers' in meta:
                run.update(failure_stage='source',highs_started=False)
            reason=run['diagnostic']
        run.update(meta,attempt=n,generation_seconds=gen,model_changed=changed)
        if recheck:
            run.update(interaction=recheck['interaction'],rechecked=True)
        if 'applied_options' in run:
            run['applied_options'].pop('log_file',None)
        api_log = target / 'llm' / f'attempt-{n:03d}' / 'calls.json'
        if api_log.is_file():
            calls=json.loads(api_log.read_text())['calls']
            def total(items):
                return sum(items) if items and all(type(v) is int for v in items) else None
            run['interaction']=dict(calls=len(calls),
                queries=[dict(kind=c['query_kind'],result_chars=c.get('result_chars'))
                         for c in calls if c.get('query_kind') in ('source','rows','columns')],
                lookups=sum(1 for call in calls
                if (call.get('reply_file') or '').startswith('query-')),
                http_attempts=total([call.get('http_attempts') for call in calls]),
                usage={k:total([(call.get('usage') or {}).get(k) for call in calls])
                       for k in ('input_tokens','output_tokens','total_tokens')})
        attempts.append(run)
        if reason:
            run['failure_reason']=reason[:3000]
        save_json(folder/'trial.json',run)
        if not reason or n>=max_attempts:
            break
        if violation:
            feedback=violation.feedback()
            protocol['guard_feedback']='keyword-v2'
        elif run.get('failure_stage')=='flat_zinc':
            feedback=flat_feedback(run)
            protocol['guard_feedback']='flat-zinc-v1'
        else:
            feedback=repair_hint(reason,group)
    final=attempts[-1]
    check_reference(final,case,model,budget,group)
    save_json(folder/'trial.json',final)
    own.update(valid=final['valid'],candidate_generation_seconds=sum(x['generation_seconds'] for x in attempts),
        wall_seconds=clock()-t0,api_error=bool(final.get('api_error')))
    save_json(work/'report.json',own)
    return own

def work_once(cfg):
    extra=cfg.get('extra_case')
    group=cfg.get('group')
    if group not in (('C','D') if extra is not None else ('D',)) or cfg.get('context') not in ('matched','extended'):
        raise ValueError('Invalid group or context')
    case=extra if extra is not None else BY_NAME[cfg['instance']]
    if not isinstance(case,dict) or case.get('instance')!=cfg['instance']:
        raise ValueError('算例与调用信息不一致')
    source=Path(cfg['source'])
    if file_hash(source)!=case['source_sha256']:
        raise ValueError('MPS 文件与上轮指纹不同')
    extended=cfg['context']=='extended'
    work=Path(cfg['folder'])
    if cfg.get('recheck'):
        return run_case(source,case,work,group,None,{},extended=extended,manual=extra is not None,
                        expected_input=cfg.get('expected_input'),recheck=cfg['recheck'])
    evidence=get_evidence(case['instance'],Path(cfg['index']) if cfg.get('index') else None,
                         Path(cfg['models']) if cfg.get('models') else None,extended)
    if cfg.get('preview'):
        target=work/'input'
        _,summary=prepare_input(source,case,target)
        task,stats=input_stats(target,summary,evidence,extended)
        save_json(work/'preview.json',dict(task=task,sampling=stats,system=system_prompt(group)))
        return
    client=LLMClient(cfg['base_url'],cfg.get('key',''),cfg['model'],timeout=POLICY['llm_timeout'],
                     wire_api=cfg['wire'],json_mode=True,retries=POLICY['llm_retries'])
    return run_case(source,case,work,group,client,evidence,extended=extended,manual=extra is not None,
                    expected_input=cfg.get('expected_input'))

if __name__=='__main__':
    cfg=json.load(sys.stdin)
    try:
        work_once(cfg)
    except Exception as exc:
        msg=str(exc)
        if cfg.get('key'):
            msg=msg.replace(cfg['key'],'[redacted]')
        save_json(Path(cfg['folder'])/'error.json',dict(reason=f'{type(exc).__name__} {msg[:1200]}'))
        sys.exit(2)
