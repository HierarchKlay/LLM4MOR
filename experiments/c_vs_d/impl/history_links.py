"""Read-only import of original A/C measurements. No old paths are executed or followed."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import tempfile

from additions import stem
from mip_to_cp.performance import _admissible
from paired import _conflict, _q, _snapshot, _time, _usable

MAX_BYTES = 64 * 1024 * 1024
MATCH = 'MPS 与 DZN 指纹一致'
LEGACY = '旧版逐例报告'
PACKAGED = '随包固定样本'
SUMMARY = 'C/D 完整摘要'
HASH = re.compile('[0-9a-f]{64}')
NAME = re.compile(r'[\w .+()@-]{1,180}')


def _require(condition, msg):
    if not condition:
        raise ValueError(msg)


def _obj(v):
    return v if isinstance(v, dict) else {}


def _reject(_):
    raise ValueError('报告含非有限数值')


def read_document(data):
    _require(0 < len(data) <= MAX_BYTES, '请选择非空的逐例 JSON 文件，最大 64 MiB')
    try:
        doc = json.loads(data.decode('utf-8-sig'), parse_constant=_reject)
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError('无法解析报告，请选择原始 report.json') from None
    _require(isinstance(doc, dict), '需要单例报告或有输入指纹的 C/D 完整摘要')
    return doc


def _label(value):
    if isinstance(value, str) and NAME.fullmatch(value.strip()) and value.strip()[0] not in '=+@-':
        return value.strip()
    return ''


def _identity(case, row):
    old = row.get('instance')
    _require(isinstance(old, str) and old and old==old.strip(), '报告缺少有效原算例名')
    stem(old)
    # Old labels remain subject to the same eligibility policy as current inputs.
    # Use the source label as text only. No file paths from old JSON are opened.
    source = row.get('source')
    if isinstance(source, str) and source:
        stem(re.split(r'[/\\]', source)[-1])
    for item in _obj(row.get('history')).values():
        if isinstance(item,dict) and item.get('original'):
            stem(item['original'])
    _require(row.get('source_sha256') == case['source_sha256'],
             '原始 MPS 指纹不一致或缺失。请使用当时的原文件，重新压缩也会改变指纹。')
    if row.get('dzn_sha256') is not None:
        _require(row['dzn_sha256'] == case['dzn_sha256'], '规范数据 DZN 指纹不一致')
    mat = _obj(row.get('matrix'))
    for k in ('sense','n_variables','n_constraints','n_nonzeros'):
        if k in mat and k in case['matrix']:
            _require(mat[k] == case['matrix'][k], '原始模型的维度或目标方向与当前算例不一致')
    return old


def _scalar(v):
    return (isinstance(v, str) and len(v) <= 256) or _time(v) or (
        type(v) in (float, int) and math.isfinite(v))


def _number(v):
    if v is None:
        return None
    _require(_scalar(v) and (not isinstance(v,str) or re.fullmatch(
        r'[+-]?\d{1,120}(?:/[1-9]\d{0,119}|(?:\.\d*)?(?:[Ee][+-]?\d{1,3})?)?', v)),
        '报告目标或界数值无效')
    _require(_q(v) is not None and math.isfinite(float(_q(v))), '报告存在无效数值')
    return v


def _clean_run(run, arm, sense, limit):
    """Copy only public numerical results. Discard paths, API traffic, solutions and claims."""
    _require(isinstance(run,dict) and run, '缺少记录')
    _require(not run.get('inherited_from') and run.get('kind') != 'keep_mip', '沿用 A 的结果不能作为独立的 C')
    _require(not any(run.get(k) for k in ('watchdog','infrastructure_error','api_error','gap_termination',
             'gap_limited')) and run.get('valid') is not False and not _conflict(run)
             and _admissible(run) and run.get('checker_accepted') is not False, '结果失败、回验未通过或存在冲突')
    _require(run['status'] in ('OPTIMAL','FEASIBLE','INFEASIBLE','UNKNOWN') and _time(run.get('seconds')),
             '缺少有效终态或墙钟用时')
    if run['status']=='INFEASIBLE':
        _require(run.get('original_objective') is None, '不可行结论与原始解冲突')
    _require(run.get('verification') in ('PASS','NO_SOLUTION',None), '回验状态无效')
    perf = _obj(run.get('performance'))
    _require(perf.get('sense',sense)==sense, '目标方向不一致')
    _require(_time(limit) and limit>0 and perf.get('limit_seconds',limit)==limit, '时限缺失或记录不一致')
    if arm=='C':
        _require(limit == 300, f'历史 C 时限为 {limit} 秒，当前配对要求 300 秒')
        _require(run.get('cp_started') is not False and run.get('backend_num_workers',1)==1,
                 '未确认单线程 CP-SAT 运行')
        version = run.get('solver_version') or run.get('version')
        _require(str(version)=='9.15', '缺少 CP-SAT 9.15 版本记录或版本不一致')
        _require(run.get('backend') in (None,'CP-SAT','MiniZinc + CP-SAT') and
                 run.get('solver_id') in (None,'cp-sat','com.google.or-tools','org.google.or-tools',
                 'com.google.ortools','org.google.ortools','com.google.ortools.sat'), '历史 C 后端与 CP-SAT 不符')
        applied = _obj(run.get('applied_options'))
        for field,value in [('num_workers',1),('random_seed',0),('relative_gap_limit',0),('absolute_gap_limit',0)]:
            _require(applied.get(field,value)==value,'实际求解参数不一致')
    else:
        _require(run.get('backend') in (None,'HiGHS') and run.get('highs_started') is not False,
                 'A 缺少有效的原始 MIP 求解记录')
        version = run.get('version')
    result = dict(status=run['status'], verification=run.get('verification'),
                  backend='HiGHS' if arm=='A' else 'MiniZinc + CP-SAT',
                  version=_label(str(version)) if version is not None else None,
                  original_objective=_number(run.get('original_objective')),
                  original_bound=_number(run.get('original_bound')))
    if arm=='C':
        result['solver_version']=result['version']
    for k in ('seconds','solve_seconds','input_seconds','flatten_seconds','generation_seconds',
              'first_solution_seconds','proof_seconds','attempt'):
        if _time(run.get(k)):
            result[k]=run[k]
    if run.get('kind') in ('feasible_set','optimality_only'):
        result['kind']=run['kind']
    if type(run.get('model_changed')) is bool:
        result['model_changed']=run['model_changed']
    check = _obj(run.get('official_checker')).get('accepted',run.get('checker_accepted'))
    if type(check) is bool:
        result['official_checker']={'accepted':check}
    ref = _obj(run.get('reference_comparison')).get('status',run.get('reference_status'))
    if ref in ('MATCH','CONSISTENT','NO_COMPARISON'):
        result['reference_comparison']={'status':ref}
    points=[]
    for raw in perf.get('checkpoints') or []:
        if not isinstance(raw,dict) or raw.get('seconds') not in (60,300,limit):
            continue
        _require(all(x['seconds']!=raw['seconds'] for x in points),'存在重复截点')
        _require(raw.get('proof_status') in (None,'INFEASIBLE','OPTIMAL') and
                 raw.get('incumbent_status') in ('verified','solver_reported','no_incumbent','unobserved'),
                 '截点状态缺失或无效')
        pt={k:raw[k] for k in ('seconds','proof_status','incumbent_status') if k in raw}
        for k in ('original_objective','original_bound','relative_gap','absolute_gap'):
            pt[k]=_number(raw.get(k))
        points.append(pt)
    result['performance']=dict(sense=sense,limit_seconds=limit,checkpoints=sorted(points,key=lambda p:p['seconds']))
    if arm=='C':
        _require(any(x['seconds']==300 for x in points),'缺少 300 秒截点')
        for p in points:
            cutoff=p['seconds']
            point=_snapshot(result,cutoff)
            _require(_usable(result,point,sense,cutoff) and (not point['proof'] or point['proof_seconds'] is not None),
                     f'{cutoff} 秒的回验、证明或计时记录不一致')
    return result


def _protocol(row, raw, kind, doc):
    """Inputs must refer to a real, blind independent CP run on the same objective."""
    _require(row.get('dzn_sha256'), '缺少原规范数据指纹，无法复用 C')
    _require(isinstance(raw,dict), '历史 C 字段不完整')
    _require(not raw.get('inherited_from') and raw.get('kind')!='keep_mip'
             and row.get('candidate_source')!='routed_highs'
             and _obj(row.get('routing')).get('decision')!='keep_mip','C 沿用 A，未生成独立的 CP 结果')
    if kind == LEGACY:
        _require(row.get('input_mode')=='blind' and row.get('candidate_source') in ('live_llm','llm'),
                 '需要独立的盲测 LLM 改写记录')
        protocol = _obj(row.get('protocol'))
    elif isinstance(_obj(row.get('C')).get('attempts'),list):
        protocol = _obj(row['C'].get('protocol'))
    else:
        protocol = _obj(doc.get('protocol'))
    _require(not protocol.get('baseline_feedback') and not protocol.get('historical_feedback'),
             '历史 C 使用过基线反馈')
    _require(protocol.get('clock')=='engine_input_wall', '历史 C 计时口径不一致')
    _require(protocol.get('seconds')==300 and row.get('limit_seconds',300)==300, '历史 C 时限与本批 300 秒不一致')
    _require(row.get('workers',1)==1, '历史 C 求解线程数不兼容')
    _require(protocol.get('workers')==1 and protocol.get('seed')==0 and
             protocol.get('rel_gap',protocol.get('relative_gap_limit'))==0 and
             protocol.get('abs_gap',protocol.get('absolute_gap_limit'))==0, '历史 C 的线程、种子或 Gap 不兼容')
    _require(protocol.get('matrix_context','summary')=='summary','历史 C 未使用矩阵采样方式')
    _require(protocol.get('cp_search','free')=='free','历史 CP-SAT 搜索设置不兼容')
    context=protocol.get('context') or (doc.get('context') if row.get('extra') else None) or 'matched'
    _require(context in ('matched','extended'),'历史 C 取材方式无效')
    return dict(context=context,seconds=300,clock='engine_input_wall',workers=1,seed=0,rel_gap=0,abs_gap=0)


def frozen_sampling(review):
    """The legacy review's sha256 describes the C output model, never its inputs."""
    review = _obj(review)
    return {k: review[k] for k in ('main_sha256', 'summary_sha256', 'files') if k in review}


def _sampling(row, review):
    src = _obj(_obj(row.get('C')).get('sampling')) or frozen_sampling(review)
    stats = {k:src[k] for k in ('main_sha256','summary_sha256','first_task_sha256','sha256')
             if isinstance(src.get(k),str) and HASH.fullmatch(src[k])}
    if type(src.get('files')) is int and src['files']>=0:
        stats['files']=src['files']
    elif isinstance(row.get('evidence'),list):
        stats['files']=len(row['evidence'])
    return stats


def _candidate(case,row,doc,kind,batch,digest,review=None):
    old=_identity(case,row)
    groups=_obj(row.get('groups')) if kind==LEGACY else row
    model=row.get('llm_model') if kind==LEGACY else (doc.get('model') if row.get('extra') else None)
    if model is None:
        model=''
    if not isinstance(model,str) or not re.fullmatch(r'[\w][\w .+()@:/-]{0,178}',model) or '://' in model:
        model=''
    match=MATCH if row.get('dzn_sha256') else '原始 MPS 指纹一致，缺少 DZN'
    base=dict(original=old,batch=batch,match=match,model=model,source=kind,report_sha256=digest,
              source_sha256=case['source_sha256'],dzn_sha256=row.get('dzn_sha256'))
    records={}
    notes=[]
    for arm in 'AC':
        if not groups.get(arm):
            continue
        try:
            _require(not _obj(row.get('history')).get(arm),'该组本身已是历史关联，请直接选择原始报告')
            raw=groups[arm]
            _require(isinstance(raw,dict), '组记录不是有效对象')
            if 'attempts' in raw:
                _require(arm=='C' and raw.get('group')=='C' and raw.get('valid') is True and raw['attempts']
                    and all(raw.get(k)==case[k] for k in ('source_sha256','dzn_sha256')),
                    '完整摘要中的组别或指纹不一致')
                _require(raw.get('instance',old)==old, '摘要中的历史 C 算例名不符')
                raw=raw['attempts'][-1]
            policy=_protocol(row,raw,kind,doc) if arm=='C' else {}
            limit=(_obj(raw.get('performance')).get('limit_seconds') or _obj(row.get('protocol')).get('seconds')
                   or row.get('limit_seconds'))
            result=_clean_run(raw,arm,case['matrix']['sense'],limit)
            meta={**base,'limit':limit}
            if arm=='C':
                meta.update(protocol=policy,sampling=_sampling(row,review))
                if _time(row.get('candidate_generation_seconds')):
                    result['generation_seconds']=row['candidate_generation_seconds']
                if not all(k in meta['sampling'] for k in ('first_task_sha256','sha256')):
                    notes.append('旧 C 缺少完整采样指纹，按历史组统计，无法确认全部附件一致')
                if not any(p['seconds']==60 for p in result['performance']['checkpoints']):
                    notes.append('C 缺少 60 秒截点，只参加 300 秒配对')
            records[arm]=dict(meta=meta,run=result)
        except ValueError as exc:
            notes.append(arm+' · '+str(exc))
        except (KeyError,TypeError,AttributeError,OverflowError,IndexError):
            notes.append(arm+' · 历史字段无效')
    _require(records,'。'.join(notes) or '未找到可用的 A 或 C 结果')
    return dict(records=records,notice='。'.join(notes))


def candidates(case,doc,batch,digest,*,packaged=False,review=None):
    """Match on original bytes, even across renamed files. Never match by name alone."""
    if 'groups' in doc:
        kind=LEGACY
        entries=[doc]
    elif doc.get('format')=='llm4mor-cd-v2' and isinstance(doc.get('cases'),list):
        kind=PACKAGED if packaged else SUMMARY
        entries=doc['cases']
    else:
        raise ValueError('汇总表缺少输入指纹或完整实验协议，请选择旧算例目录的 report.json')
    options=[]
    issues=[]
    for row in entries:
        if not isinstance(row,dict) or row.get('source_sha256')!=case['source_sha256']:
            continue
        try:
            options.append(_candidate(case,row,doc,kind,_label(batch) or kind,digest,
                                      _obj(review).get(row.get('instance'))))
        except ValueError as exc:
            issues.append(str(exc))
        except (KeyError,TypeError,AttributeError,OverflowError,IndexError):
            issues.append('报告字段不完整，请核对原始逐例报告')
    return options,issues


def describe(option):
    info=option['records']
    header=next(iter(info.values()))['meta']
    display={k:header[k] for k in ('original','batch','match','model','source','report_sha256')}
    for arm,item in info.items():
        r=item['run']
        display[arm]=dict(status=r['status'],seconds=r['seconds'],objective=r['original_objective'],
                          limit=item['meta']['limit'])
    return dict(display,arms=''.join(info),notice=option['notice'])


def sources(work, roots, current):
    """Search only conventional old run layouts and explicit absolute directories."""
    choices=[work/'runs',work/'LLM4MOR'/'runs',work/'LLM4MOR-feat-mip-to-cp-minizinc'/'runs',
             work/'mip-rewrite-runs',*roots]
    seen=set()
    for root in choices:
        if not root.is_dir() or root.is_symlink() or root.resolve()!=root:
            continue
        for filename in ('report.json','baselines.json','mip-rewrite-summary.json'):
            for prefix in ('','*/','*/*/'):
                for p in sorted(root.glob(prefix+filename)):
                    if p in seen or p.is_symlink() or not p.is_file() or p.resolve()!=p or p.is_relative_to(current):
                        continue
                    if any(part.startswith('.') for part in p.relative_to(root).parts):
                        continue
                    if filename=='baselines.json' and (p.parent/'report.json').exists():
                        continue
                    seen.add(p)
                    parts=p.relative_to(root).parts
                    label=parts[0] if len(parts)>1 else root.name
                    yield p,label


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def digest_of(value):
    return sha256(json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,
                             separators=(',',':')).encode()).hexdigest()


def store(path,case,links):
    """Atomically replace only the local sidecar. Original history stays read-only."""
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError('关联记录路径无效')
    data=dict(schema=1,instance=case['instance'],source_sha256=case['source_sha256'],
              dzn_sha256=case['dzn_sha256'],links=links)
    payload=dict(data,checksum=digest_of(data))
    with tempfile.NamedTemporaryFile('w',dir=path.parent,encoding='utf-8',delete=False) as out:
        tmp=Path(out.name)
        try:
            json.dump(payload,out,ensure_ascii=False,allow_nan=False,indent=2)
            out.flush()
            tmp.replace(path)
        finally:
            tmp.unlink(missing_ok=True)


def restore(path,case):
    if path.is_symlink():
        raise ValueError('历史关联文件不能是符号链接')
    if not path.exists():
        return {}
    data=read_document(path.read_bytes())
    _require(data.pop('checksum',None)==digest_of(data) and data.get('schema')==1 and
             all(data.get(k)==case[k] for k in ('instance','source_sha256','dzn_sha256')),
             '关联记录校验失败，请核查历史快照')
    links=data['links']
    _require(isinstance(links,dict) and links.keys() <= {'A','C'},'无效的关联组别')
    for arm,item in links.items():
        meta=item['meta']
        _identity(case,dict(meta,instance=meta['original']))
        if arm=='C':
            _require(meta['dzn_sha256']==case['dzn_sha256'],'C 输入指纹不一致')
            _require(_protocol(meta,item['run'],SUMMARY,meta)==meta['protocol'],'C 配对协议不一致')
        item['run']=_clean_run(item['run'],arm,case['matrix']['sense'],meta['limit'])
    return links
