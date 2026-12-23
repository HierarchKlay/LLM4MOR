"""A localhost-only sidecar. It never modifies the old application or its runs."""
import additions
import saved_d
import history_links as archive
import argparse, fcntl, hashlib, json, os, secrets, re, subprocess, sys, tempfile, threading, time, urllib.parse
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from engine import (BY_NAME, CASES, HERE, POLICY, LEGACY_POLICY, GUARD_POLICY, REVISION,
                    D_VALIDATION, emit, file_hash, save_json)
from llm_client import api_key_for
from paired import analyze, csv_text
from mip_to_cp.connection import diagnose
from mip_to_cp.prepare import instance_name,preferred_models

PILOT = {c['tier']:c['instance'] for c in CASES if c.get('pilot')}

def ident(path):
    return hashlib.sha256(str(path).encode()).hexdigest()

def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))

def history():
    p=HERE/'review.json'
    if not p.exists():
        return {}
    return {k:v for k,v in read_json(p).items() if k in BY_NAME and
            v.get('source_sha256')==BY_NAME[k].get('source_sha256')}

def match_input(stats, review):
    if not stats or not review:
        return {}
    return {k:stats[k]==review[k] for k in ('main_sha256','summary_sha256','files','first_task_sha256','sha256') if k in stats and k in review}

def settings(data):
    for k in ('model','base_url','key','wire'):
        if type(data.get(k,'')) is not str or any(ch in data.get(k,'') for ch in '\r\n\0'):
            raise ValueError('接口设置应为单行文字')
    base=data.get('base_url','').strip().rstrip('/')
    try:
        url=urllib.parse.urlsplit(base)
        _=url.port
        base.encode('ascii')
    except (ValueError,UnicodeError):
        raise ValueError('请核对地址和端口') from None
    if (url.scheme not in ('http','https') or not url.hostname or url.username is not None
            or url.query or url.fragment or any(c.isspace() for c in base)):
        raise ValueError('请输入有效的 API 基础地址，密钥单独填写')
    if url.path.lower().endswith(('/chat/completions','/responses')):
        raise ValueError('请去掉地址末尾的接口路径，程序会按协议自动追加')
    model=data.get('model','').strip()
    wire=data.get('wire','chat')
    if wire not in ('chat','responses') or not model:
        raise ValueError('请检查模型标识和接口类型')
    key=data.get('key','').strip()
    if not key and base==os.getenv('LLM_BASE_URL','').rstrip('/'):
        key=api_key_for(base)
    if key and (not key.isascii() or not key.isprintable() or any(c.isspace() for c in key)):
        raise ValueError('密钥应为单行 ASCII 字符，请去掉空格及 Bearer 前缀')
    return dict(base_url=base,model=model,wire=wire,key=key)

def context_of(data):
    mode=data.get('context','matched')
    if mode not in ('matched','extended'):
        raise ValueError('取材方式无效')
    return mode

def worker_env():
    return {k:v for k,v in os.environ.items() if not k.startswith(('OPENAI_','LLM_'))}

def group_view(r,own=None):
    pt=(r.get('performance',{}).get('checkpoints') or [{}])[-1]
    valid=r.get('valid',True) if own is not None else True
    return dict(valid=valid,status=r['status'],proof=pt.get('proof_status') if valid else None,
        seconds=r.get('seconds'),solve_seconds=r.get('solve_seconds'),flatten_seconds=r.get('flatten_seconds'),
        export_seconds=r.get('export_seconds'),first_solution_seconds=r.get('first_solution_seconds'),
        generation_seconds=own['candidate_generation_seconds'] if own else r.get('generation_seconds'),
        verification=r.get('verification'),kind=r.get('kind'),changed=r.get('model_changed'),
        checker=(r.get('official_checker') or {}).get('accepted'),
        reference=(r.get('reference_comparison') or {}).get('status'),attempt=r.get('attempt'),
        submission=own.get('submission',1) if own else None,reason=(r.get('failure_reason') or '')[:1400],
        guard_issue=r.get('guard_issue'),helpers=r.get('helpers'),failure_stage=r.get('failure_stage'),
        flat_primitive=r.get('flat_primitive'),compiled=r.get('compiled'))

def clean_export(rec):
    # Remove paths, model text, raw API traffic, sensitive connection fields and diagnostics.
    if 'attempts' not in rec:
        return dict(valid=False,status='ERROR',failure_type='worker_error',submission=rec.get('submission',1))
    out={k:rec.get(k) for k in ('group','instance','valid','source_sha256','dzn_sha256','evidence_count','history_evidence_count',
        'sampling','evidence_count_matches','preparation_seconds','candidate_generation_seconds','wall_seconds','api_error')}
    out['protocol']={k:v for k,v in rec.get('protocol',{}).items() if k in
        ('clock','seconds','workers','jobs','seed','rel_gap','abs_gap','context','compiler','prompt_sha256',
         'guard_feedback','cohort','adapter','generation','d_validation')}
    keys=('cp_started solver_version backend_num_workers fzn_sha256 status solver_status verification version backend seconds solve_seconds input_seconds native_input_seconds '
        'adapter_seconds read_model_seconds flatten_seconds export_seconds generation_seconds verification_seconds '
        'objective bound original_objective original_bound proof_seconds first_solution_seconds attempt model_changed kind '
        'compiled model_sha256 mps_sha256 performance solver_stats progress_complete gap_limited applied_options '
        'helpers failure_stage flat_constraint rechecked valid bound_scope watchdog infrastructure_error api_error highs_started interaction').split()
    if rec.get('recheck'):
        out['recheck']={k:rec['recheck'][k] for k in ('submission','attempt','candidate_sha256')}
    out['submission']=rec.get('submission',1)
    out['attempts']=[]
    for r in rec['attempts']:
        t={k:r[k] for k in keys if k in r}
        t.update(contradiction=bool(r.get('contradiction')),reference_status=r.get('reference_comparison',{}).get('status'),
                 checker_accepted=r.get('official_checker',{}).get('accepted'))
        out['attempts'].append(t)
    return out

class Desk:
    def __init__(self,root,data,history_dirs=()):
        self.history_dirs=history_dirs
        self.links={}
        self.offers={}
        self.busy_history=False
        self.root=root
        self.data=data.resolve()
        self.cases=dict(BY_NAME)
        self.busy_add=False
        self.stage=''
        self.notice=''
        self.group='D'
        self.review=history()
        self.busy_preview=False
        self.busy_probe=False
        self.active=None
        self.running=False
        self.stop=threading.Event()
        self.lock=threading.RLock()
        self.sources={}
        self.reason={}
        self.results={}
        self.base=os.getenv('LLM_BASE_URL','')
        if any(ch in self.base for ch in ('?','#','@')):
            self.base=''
        self.model=os.getenv('LLM_MODEL','')
        self.wire='chat'
        self.path=root/'campaign.json'
        self.profile=read_json(self.path) if self.path.exists() else {}
        self.policy=self.profile.get('policy') if self.profile else POLICY
        if self.policy not in (POLICY,LEGACY_POLICY,GUARD_POLICY):
            raise ValueError('实验版本与目录不一致，请用 --tag 建立新批次。')
        self.model=self.profile.get('model',self.model)
        self.wire=self.profile.get('wire',self.wire)
        self.index=next((p for p in (data/'index'/'MIPLIB2017_index.csv',data/'index'/'MIPLIB2017_coverage.csv',
                        data/'MIPLIB2017_offline_index.zip') if p.is_file()),None)
        self.models=preferred_models(data)
        if not self.models.exists():
            self.models=None
        candidates={}
        for p in (data/'instances').rglob('*'):
            if p.name.lower().endswith(('.mps','.mps.gz')) and p.is_file():
                name=instance_name(p)
                if name in BY_NAME:
                    candidates.setdefault(name,[]).append(p)
        for name,c in BY_NAME.items():
            selected=candidates.get(name,[])
            try:
                ok=[p for p in selected if file_hash(p)==c['source_sha256']]
                if ok:
                    self.sources[name]=ok[0]
                else:
                    self.reason[name]='MPS 指纹与历史不同，请放回原文件。' if selected else '未找到历史 MPS 文件'
            except OSError:
                self.reason[name]='无法读取原文件'
            self.load_result(c,'D')
        for case,source in additions.restore(root,BY_NAME):
            name=case['instance']
            self.cases[name]=case
            if source:
                self.sources[name]=source
            else:
                self.reason[name]='追加算例副本缺失或变更，请恢复原副本'
            for group in 'CD':
                self.load_result(case,group)
            linked=archive.restore(root/'added'/name/'history.json',case)
            if linked:
                if 'C' in linked and ('C',name) in self.results:
                    raise ValueError('本批次已有同名 C 记录和历史 C 关联，请检查本地文件。')
                self.links[name]=linked
        self.stage=self.check
        emit(self.stage)

    @property
    def check(self):
        nf=sum(n in self.sources for n in BY_NAME)
        messages=[f'原始 MPS 核对通过 {nf}/{len(CASES)}']
        if len(self.cases)>len(CASES):
            messages.append(f'追加就绪 {len(self.sources)-nf}/{len(self.cases)-len(CASES)}')
        if not self.index:
            messages.append('缺少索引，仅使用矩阵')
        elif not self.models:
            messages.append('缺少 models，仍可使用索引说明和矩阵')
        return '。'.join(messages)

    def load_result(self,c,group):
        name=c['instance']
        path=self.root/group/name/'current.json'
        if not path.exists():
            return
        record=read_json(path)
        if (not self.profile or record.get('source_sha256',c['source_sha256'])!=c['source_sha256']
                or record.get('dzn_sha256',c['dzn_sha256'])!=c['dzn_sha256']
                or record.get('instance',name)!=name or record.get('group',group)!=group
                or record.get('protocol',{}).get('context',self.profile.get('context'))!=self.profile.get('context')):
            raise ValueError('旧记录和当前批次不匹配，请使用新批次名')
        if group=='D':
            saved_d.explain_legacy_rejections(self.root,name,record)
        self.results[group,name]=record

    def choices(self):
        with self.lock:
            known={name.casefold() for name in self.cases}
        paths=additions.discover(self.data)
        rows=additions.catalog(self.index)
        return dict(ok=True,choices=[dict(name=name,tier=rows.get(name,{}).get('tier','P4'))
                    for name in sorted(paths,key=str.casefold) if name.casefold() not in known])

    def add(self,data,upload=None):
        names=data.get('names')
        if not isinstance(names,list) or not names or any(not isinstance(n,str) for n in names):
            raise ValueError('请填写算例名，或选择一个或多个文件')
        with self.lock:
            self.available()
            known={name.casefold() for name in self.cases}
            number=1+max((int(c['id'][4:]) for c in self.cases.values() if c.get('extra')),default=0)
            self.busy_add=True
        added,issues=[],[]
        try:
            paths={} if upload else additions.discover(self.data)
            rows={} if upload else additions.catalog(self.index)
            for i,raw in enumerate(names,1):
                self.stage=f'本地校验 {i}/{len(names)} · {raw[:100]}'
                try:
                    case,source=additions.add_one(self.root,raw.strip(),paths,known,rows,number,worker_env(),upload)
                except (OSError,ValueError) as exc:
                    issues.append(dict(name=raw,reason=str(exc)[:360]))
                    continue
                name=case['instance']
                with self.lock:
                    self.cases[name]=case
                    self.sources[name]=source
                    known.add(name.casefold())
                    added.append(name)
                    number+=1
            if added:
                save_json(self.root/'mip-rewrite-summary.json',self.summary())
            return dict(ok=True,added=added,issues=issues)
        finally:
            with self.lock:
                self.busy_add=False
                self.stage=f'已追加 {len(added)} 例，未添加 {len(issues)} 例。未运行求解。'

    def decorate(self,case):
        """Build a read-only view for scoring and exports. Workers receive the original case."""
        linked=self.links.get(case['instance'])
        if not linked:
            return case
        return dict(case,history={g:item['meta'] for g,item in linked.items()},
                    **{g:item['run'] for g,item in linked.items()})

    def history_case(self,name,require_source=True):
        if not isinstance(name,str) or not self.cases.get(name,{}).get('extra'):
            raise ValueError('只允许为手动追加的算例关联历史')
        if require_source and name not in self.sources:
            raise ValueError('追加算例副本未就绪，请恢复原输入')
        return self.cases[name]

    def history_scan(self,name,upload=None):
        with self.lock:
            self.available()
            case=self.history_case(name)
            self.busy_history=True
        try:
            if file_hash(self.sources[name])!=case['source_sha256']:
                raise ValueError('批次副本已更改，请恢复原输入')
            found,issues=[],[]
            def collect(doc,label,digest,packaged=False):
                options,errors=archive.candidates(case,doc,label,digest,packaged=packaged,review=self.review if packaged else None)
                found.extend(options)
                issues.extend(errors)
            if upload is None:
                collect(dict(format='llm4mor-cd-v2',protocol=POLICY,cases=CASES),
                        archive.PACKAGED,POLICY['cohort_sha256'],True)
                failed=0
                for path,label in archive.sources(self.root.parent.parent,self.history_dirs,self.root):
                    try:
                        with path.open('rb') as stream:
                            raw=stream.read(archive.MAX_BYTES+1)
                        if len(raw)>archive.MAX_BYTES:
                            failed+=1
                            continue
                        # Avoid parsing unrelated large result files.
                        if case['source_sha256'].encode('ascii') not in raw:
                            continue
                        collect(archive.read_document(raw),label,hashlib.sha256(raw).hexdigest())
                    except (OSError,ValueError,RecursionError):
                        failed+=1
                if failed:
                    issues.append(f'{failed} 份文件过大、无法解析或读取，已跳过。')
            else:
                doc=archive.read_document(upload)
                collect(doc,'手动选择',hashlib.sha256(upload).hexdigest())
            if not found and not issues:
                issues.append('未找到相同的原始 MPS 指纹。请选旧算例目录内的 report.json，核对文件是否经过修改或重压缩。')
            snapshots={}
            displayed=[]
            seen=set()
            for option in found:
                view=archive.describe(option)
                signature=archive.digest_of(option)
                if signature in seen:
                    continue
                seen.add(signature)
                token=secrets.token_hex(16)
                snapshots[token]=option
                notes=[view['notice']]
                if 'C' in option['records']:
                    meta=option['records']['C']['meta']
                    if self.profile and meta['model'] and self.profile['model']!=meta['model']:
                        notes.append('模型标识与本批不同，只展示不计胜负')
                    if self.profile and meta['protocol']['context']!=self.profile['context']:
                        notes.append('取材模式与本批不同，只展示不计胜负')
                if view['source']==archive.PACKAGED:
                    notes.append('同一输入也在固定样本中，合并查看时请避免重复计数')
                displayed.append(dict(view,id=token,notice='。'.join(n for n in notes if n)))
            with self.lock:
                self.offers[name]=snapshots
            return dict(ok=True,options=displayed,issues=list(dict.fromkeys(issues))[:12])
        finally:
            with self.lock:
                self.busy_history=False

    def history_change(self,data,unlink):
        name,arms=data.get('instance'),data.get('arms')
        with self.lock:
            self.available()
            case=self.history_case(name,not unlink)
            if arms not in ('A','C','AC'):
                raise ValueError('请选择 A、C 或 A + C')
            after=dict(self.links.get(name,{}))
            if unlink:
                if any(g not in after for g in arms):
                    raise ValueError('关联已变化，请刷新页面核对')
                for g in arms:
                    del after[g]
            else:
                token=data.get('id')
                option=self.offers.get(name,{}).get(token) if isinstance(token,str) else None
                if not option or any(g not in option['records'] for g in arms):
                    raise ValueError('候选已失效或所选组不可用，请重新查找')
                if any(g in after or (g,name) in self.results for g in arms):
                    raise ValueError('所选组已有结果或历史关联，当前记录不会被覆盖')
                if file_hash(self.sources[name])!=case['source_sha256']:
                    raise ValueError('输入副本已更改，无法关联')
                when=archive.timestamp()
                for g in arms:
                    item=option['records'][g]
                    after[g]=dict(item,meta=dict(item['meta'],linked_at=when))
            previous=self.links.get(name,{})
            self.links[name]=after
            try:
                report=self.summary()
                archive.store(self.root/'added'/name/'history.json',case,after)
            except Exception:
                self.links[name]=previous
                raise
            self.offers.pop(name,None)
            msg=f'{name} · '+('已解除 ' if unlink else '已关联历史 ')+ ' + '.join(arms)+'。原记录保留，未提交求解。'
            self.stage=msg
            try:
                save_json(self.root/'mip-rewrite-summary.json',report)
            except OSError:
                msg+=' 汇总文件未写入，请检查磁盘并从页面重新导出。'
            return dict(ok=True,message=msg)

    def pilot(self):
        return [PILOT[t] if PILOT.get(t) in names else min(names,key=lambda n:BY_NAME[n]['matrix']['n_nonzeros'])
                for t in ('P3','P4','P2','P1')
                if (names:=[n for n in BY_NAME if n in self.sources and BY_NAME[n]['tier']==t])]

    def reference_input(self,name):
        if name in BY_NAME:
            return archive.frozen_sampling(self.review.get(name))
        if 'C' in self.links.get(name,{}):
            return self.links[name]['C']['meta'].get('sampling')
        return self.results.get(('C',name),{}).get('sampling')

    def pairs(self):
        with self.lock:
            cases=[self.decorate(c) for c in self.cases.values()]
            report=analyze(cases,self.results,self.sources)
            aligned=[]
            for c in cases:
                n=c['instance']
                a=match_input(self.results.get(('D',n),{}).get('sampling'),self.reference_input(n))
                if {'main_sha256','summary_sha256','files'}<=a.keys() and all(a.values()):
                    aligned.append(c)
            subset=analyze(aligned,self.results,self.sources)
            for t in report:
                report[t]['aligned']=subset[t]['summary']
                report[t]['by_cohort']={}
            if len(cases)>len(CASES):
                for scope,extra in [('fixed',False),('extra',True)]:
                    split=analyze([c for c in cases if bool(c.get('extra'))==extra],self.results,self.sources)
                    for t,b in report.items():
                        b['by_cohort'][scope]=dict(strata=split[t]['strata'],summary=b['cohorts'][scope],
                                                  aligned=subset[t]['cohorts'][scope])
            return report

    def state(self):
        with self.lock:
            rows=[]
            for c in self.cases.values():
                name=c['instance']
                row={k:c[k] for k in ('id','instance','tier','subtier','matrix','origin','indexed') if k in c}
                row.update(ready=name in self.sources,reason=self.reason.get(name,''),extra=bool(c.get('extra')),
                           A=None,C=None,D=None,history_files=c.get('evidence_count'))
                links=self.links.get(name,{})
                if links:
                    row['history']={g:item['meta'] for g,item in links.items()}
                    for g,item in links.items():
                        run=item['run']
                        row[g]=group_view(run)
                        row[g].update(historical=True,original_objective=run.get('original_objective'),
                                      original_bound=run.get('original_bound'))
                        if g=='A':
                            row[g]['snapshots']=run['performance']['checkpoints']
                if not row['extra']:
                    row['A']=group_view(c['A'])
                    row['A']['snapshots']=c['A']['performance']['checkpoints']
                    row['C']=group_view(c['C'])
                for group in ('CD' if row['extra'] else 'D'):
                    rec=self.results.get((group,name))
                    if rec and rec.get('attempts'):
                        item=group_view(rec['attempts'][-1],rec)
                        item['sampling']=rec.get('sampling')
                        if group=='D':
                            item.update(d_validation=rec.get('protocol',{}).get('d_validation','source_v2'),
                                        rechecked=bool(rec.get('recheck')),can_recheck=saved_d.eligible(rec))
                            item['alignment']=match_input(rec.get('sampling'),self.reference_input(name))
                        item['lookups']=sum((a.get('interaction') or {}).get('lookups',0) for a in rec['attempts'])
                        row[group]=item
                    elif rec:
                        row[group]=dict(valid=False,status='ERROR',reason=rec.get('reason','任务中断'))
                rows.append(row)
            return dict(running=self.running,stage=self.stage,group=self.group,notice=self.notice,base_url=self.base,
                        model=self.model,wire=self.wire,root=str(self.root),rows=rows,paired=self.pairs(),
                        context=self.profile.get('context','matched'),locked=bool(self.profile),check=self.check,
                        fixed_count=len(CASES),extra_count=len(rows)-len(CASES),
                        active=self.active,pilot=self.pilot(),tag=self.root.name,revision=REVISION,
                        stopping=self.running and self.stop.is_set(),
                        preparing=self.busy_preview or self.busy_probe or self.busy_add or self.busy_history)

    def summary(self):
        with self.lock:
            rows=[]
            for c in self.cases.values():
                r={k:c[k] for k in ('id','instance','tier','subtier','matrix','A','C','source_sha256',
                                    'dzn_sha256','origin','indexed') if k in c}
                name=c['instance']
                r.update(ready=name in self.sources,extra=bool(c.get('extra')))
                r=self.decorate(r)
                for group in ('CD' if r['extra'] else 'D'):
                    rec=self.results.get((group,name))
                    if rec:
                        r[group]=clean_export(rec)
                        if group=='D':
                            r[group]['alignment']=match_input(rec.get('sampling'),self.reference_input(name))
                rows.append(r)
            return dict(format='llm4mor-cd-v2',planned=len(rows),protocol=self.policy,revision=REVISION,
                next_d_protocol=dict(POLICY,d_validation=D_VALIDATION),
                context=self.profile.get('context'),model=self.profile.get('model'),wire=self.profile.get('wire'),
                cases=rows,paired=self.pairs())

    def task_input(self,name,dest,context,group='D'):
        case=self.cases[name]
        indexed=not case.get('extra') or case.get('indexed')
        expected={}
        if case.get('extra'):
            sibling=self.results.get(('D' if group=='C' else 'C',name),{})
            if group=='D' and 'C' in self.links.get(name,{}):
                stats=self.reference_input(name) or {}
                expected={k:stats[k] for k in ('first_task_sha256','sha256') if k in stats}
            if sibling.get('valid'):
                stats=sibling.get('sampling') or {}
                expected={k:stats[k] for k in ('first_task_sha256','sha256') if k in stats}
        return dict(group=group,instance=name,source=str(self.sources[name]),folder=str(dest),context=context,
                    expected_input=expected,
                    extra_case=case if case.get('extra') else None,
                    index=str(self.index) if indexed and self.index else None,
                    models=str(self.models) if indexed and self.models else None)

    def available(self):
        if self.running or self.busy_preview or self.busy_probe or self.busy_add or self.busy_history:
            raise ValueError('工作台正在处理任务，请稍后重试')

    def preview(self,data):
        name=data.get('instance')
        context=context_of(data)
        with self.lock:
            self.available()
            if not isinstance(name,str) or name not in self.sources:
                raise ValueError('该算例的 MPS 未就绪，无法预览')
            group=data.get('group','D')
            if group!='D' and not (group=='C' and self.cases[name].get('extra')):
                raise ValueError('只能预览追加算例的 C 和全部算例的 D')
            if group=='C' and 'C' in self.links.get(name,{}):
                raise ValueError('历史 C 没有本批次的生成任务')
            self.busy_preview=True
        try:
            # Isolate large parsing jobs from the server and release their memory at exit.
            with tempfile.TemporaryDirectory(prefix='input-',dir=self.root) as tmp:
                dest=Path(tmp)
                cfg=dict(self.task_input(name,dest,context,group),preview=True)
                p=subprocess.run([sys.executable,'-EsB',str(HERE/'engine.py')],cwd=dest,env=worker_env(),
                                 input=json.dumps(cfg),capture_output=True,text=True)
                if p.returncode or not (dest/'preview.json').exists():
                    err=dest/'error.json'
                    raise ValueError(read_json(err)['reason'] if err.exists() else '读取输入失败，请检查磁盘和内存')
                preview=read_json(dest/'preview.json')
                return dict(ok=True,instance=name,alignment=match_input(preview['sampling'],self.reference_input(name)) if group=='D' else {},**preview)
        finally:
            with self.lock:
                self.busy_preview=False

    def probe(self,data):
        con=settings(data)
        with self.lock:
            self.available()
            self.busy_probe=True
        try:
            result=diagnose(base=con['base_url'],model=con['model'],key=con['key'],wire=con['wire'],
                            effort=None,summary=False,timeout=30)
            return dict(ok=result['status']=='ok',message=result['report'],code=result['code'])
        finally:
            con.clear()
            with self.lock:
                self.busy_probe=False

    def detail(self,data):
        name=data.get('instance')
        if not isinstance(name,str) or name not in self.cases:
            raise ValueError('无效的算例')
        trials=self.trials('C',name) if self.cases[name].get('extra') else []
        c=self.review.get(name)
        if 'C' in self.links.get(name,{}):
            old=self.links[name]['C']['meta']['original']
            if old in BY_NAME and BY_NAME[old]['source_sha256']==self.cases[name]['source_sha256']:
                c=self.review.get(old)
        if trials:
            last=trials[-1]
            c=dict(claim={k:last[k] for k in ('kind','mapping','justification')},model=last['model'])
        return dict(ok=True,C=c,C_trials=trials,D=self.trials('D',name))

    def trials(self,group,name):
        with self.lock:
            rec=self.results.get((group,name),{})
        trials=[]
        if not rec.get('attempts'):
            return trials
        base=(self.root/group/name).resolve()
        original=rec.get('recheck') or rec
        root=(base/original['directory']).resolve()
        if root.parent!=base or not root.is_relative_to(self.root.resolve()):
            raise ValueError('无效的记录路径')
        for i,trial in enumerate(rec['attempts'],1):
            attempt=root/'input'/'llm'/f'attempt-{i:03d}'
            model=attempt/'candidate.mzn'
            # Only whitelisted artifacts of this submission. Do not reflect API settings.
            def excerpt(path,limit=75000):
                if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
                    return None
                with path.open(encoding='utf8',errors='replace') as f:
                    return f.read(limit)
            calls=[]
            for j in range(1,POLICY['max_queries_per_attempt']+2):
                prompt=attempt/('prompt.json' if j==1 else f'prompt-{j}.json')
                if not prompt.is_file():
                    break
                answer=attempt/f'query-{j}.txt'
                calls.append(dict(input=excerpt(prompt,240000),output=excerpt(answer if answer.exists() else attempt/'reply.txt')))
            trials.append(dict(status=trial.get('status'),kind=trial.get('kind'),model=excerpt(model),
                mapping=trial.get('mapping'),justification=trial.get('justification'),
                reason=trial.get('failure_reason'),guard_issue=trial.get('guard_issue'),
                helpers=trial.get('helpers'),rechecked=trial.get('rechecked'),failure_stage=trial.get('failure_stage'),
                interaction=trial.get('interaction'),calls=calls))
        return trials

    def recheck(self,data):
        with self.lock:
            self.available()
            name=data.get('instance')
            if not isinstance(name,str) or name not in self.sources:
                raise ValueError('该算例的 MPS 未就绪')
            rec=self.results.get(('D',name),{})
            if rec.get('submission',1)!=data.get('submission'):
                raise ValueError('提交已变化，请刷新后再试')
            frozen=saved_d.load_candidate(self.root,self.cases[name],rec,self.profile)
            self.running=True
            self.group='D'
            self.stop.clear()
            self.stage='D · 本地复检 '+name
            self.notice=''
            threading.Thread(target=self.loop,args=('D',[('D',name)],dict(recheck=frozen)),daemon=False).start()
            return '已提交本例的 D 本地复检，不调用 API。'

    def start(self,data):
        with self.lock:
            self.available()
            g,mode=data.get('group','D'),data.get('mode')
            scope=data.get('cohort','all')
            if (g not in ('D','C','CD') or mode not in ('pilot','all','selected','failed')
                    or scope not in ('all','fixed','extra')):
                raise ValueError('请核对运行组和范围')
            allowed={n for n,c in self.cases.items() if scope=='all' or bool(c.get('extra'))==(scope=='extra')}
            names=list(self.cases)
            if mode=='pilot':
                names=self.pilot()
            if mode=='selected':
                names=data.get('names')
                if not isinstance(names,list) or not names or any(type(n) is not str or n not in allowed for n in names):
                    raise ValueError('请先勾选当前范围内的算例')
            todo=[(arm,n) for n in dict.fromkeys(names) if n in allowed and n in self.sources
                  for arm in g if (arm=='D' or self.cases[n].get('extra'))
                  and arm not in self.links.get(n,{})
                  and not self.results.get((arm,n),{}).get('valid')
                  and ((mode=='failed') == ((arm,n) in self.results))]
            if not todo:
                raise ValueError('所选范围没有就绪的待运行项。失败项请用单独的重试入口。')
            context=context_of(data)
            con=settings(data)
            profile=dict(model=con['model'],wire=con['wire'],service_fingerprint=ident(con['base_url']),
                         policy=self.policy,context=context)
            if self.profile and self.profile!=profile:
                if self.profile.get('context')!=context or any(v.get('valid') for v in self.results.values()):
                    raise ValueError('已有批次设置。更换取材方式、模型、协议或地址请用 --tag 建新批次。')
            if self.profile!=profile:
                save_json(self.path,profile)
            self.profile=profile
            self.base,self.model,self.wire=con['base_url'],con['model'],con['wire']
            self.running=True
            self.stop.clear()
            self.group=todo[0][0]
            self.stage=f'{g} 待运行 {len(todo)} 个任务'
            self.notice=''
            threading.Thread(target=self.loop,args=(g,todo,con),daemon=False).start()
            return f'已启动 {g}，共 {len(todo)} 个任务'

    def loop(self,requested,todo,con):
        done,ok=0,0
        try:
            for i,(g,n) in enumerate(todo,1):
                if self.stop.is_set():
                    break
                prefix=f'{g} · {i}/{len(todo)} · {n} · '
                self.stage=prefix+'核对输入'
                emit(self.stage)
                base=self.root/g/n
                base.mkdir(exist_ok=True,parents=True)
                dest=Path(tempfile.mkdtemp(prefix=time.strftime('%Y%m%d-%H%M%S-'),dir=base))
                self.group=g
                self.active=n
                payload=dict(con,**self.task_input(n,dest,self.profile['context'],g))
                env=worker_env()
                with (dest/'error.log').open('wb') as err, subprocess.Popen(
                        [sys.executable,'-EsB',str(HERE/'engine.py')],cwd=dest,env=env,
                        stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=err,text=True) as p:
                    p.stdin.write(json.dumps(payload))
                    p.stdin.close()
                    for s in p.stdout:
                        self.stage=prefix+s.strip()[:180]
                        emit(self.stage)
                    status=p.wait()
                if status==0 and (dest/'report.json').is_file():
                    result=read_json(dest/'report.json')
                elif (dest/'error.json').is_file():
                    result=read_json(dest/'error.json')
                else:
                    result={'reason':f'工作进程退出 {status}，请查看 error.log'}
                if 'recheck' in con and not result.get('recheck'):
                    self.notice='复检中断，原记录保持不变。'+result.get('reason','请核对原始输入。')
                    break
                result.update(directory=dest.name,submission=self.results.get((g,n),{}).get('submission',0)+1)
                save_json(base/'current.json',result)
                with self.lock:
                    self.results[g,n]=result
                    save_json(self.root/'mip-rewrite-summary.json',self.summary())
                done+=1
                ok+=int(bool(result.get('valid')))
                if result.get('api_error'):
                    self.notice='API 请求失败，已暂停后续调用。请核对接口后继续。'
                    break
        except Exception as exc:
            self.notice='任务中断，请检查磁盘空间和权限。'+type(exc).__name__
        finally:
            con.clear()
            with self.lock:
                self.stage=f'{requested} 本批返回 {done}/{len(todo)}，有效 {ok}，失败或无效 {done-ok}'
                self.running=False
                self.active=None
                emit(self.stage)

def render_panel(token,offline=None):
    template=(HERE/'panel.html').read_text().replace('__LOCAL_TOKEN__',token)
    if offline is not None:
        snapshot=json.dumps(offline,ensure_ascii=False,separators=(',',':'),allow_nan=False).replace('<',r'\u003c')
        template=template.replace('const offline=null;', 'const offline='+snapshot+';')
    return template.replace('/*__STYLE__*/',(HERE/'panel.css').read_text(),1).replace(
        '/*__SCRIPT__*/',(HERE/'panel.js').read_text(),1)

def serve(desk,port):
    token=secrets.token_hex(24)
    panel=render_panel(token).encode()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def validhost(self):
            return self.headers.get('Host') in (f'127.0.0.1:{port}',f'localhost:{port}')
        def reply(self,body,code=200,download=None,mime=None):
            data=body if isinstance(body,bytes) else json.dumps(body,ensure_ascii=False,allow_nan=False).encode()
            self.send_response(code)
            self.send_header('Content-Type',(mime or ('text/html' if isinstance(body,bytes) else 'application/json'))+'; charset=utf-8')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(data)))
            self.send_header('X-Content-Type-Options','nosniff')
            self.send_header('Content-Security-Policy',"default-src 'none'; connect-src 'self'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            if download:
                self.send_header('Content-Disposition','attachment; filename='+download)
            self.end_headers()
            self.wfile.write(data)
        def do_GET(self):
            if not self.validhost(): return self.reply({},403)
            if self.path=='/': return self.reply(panel)
            if self.path=='/state': return self.reply(desk.state())
            if self.path=='/summary.json': return self.reply(desk.summary(),download='llm4mor-cd.json')
            if self.path=='/pairs.csv': return self.reply(csv_text(desk.pairs()).encode(),download='llm4mor-cd.csv',mime='text/csv')
            return self.reply({},404)
        def do_POST(self):
            if not self.validhost() or self.headers.get('X-Local-Token')!=token:
                return self.reply(dict(ok=False,message='请刷新页面'),403)
            try:
                url=urllib.parse.urlsplit(self.path)
                n=int(self.headers['Content-Length'] or 0)
                if url.path=='/history/file' and self.headers.get_content_type()=='application/octet-stream':
                    if not 0<n<=archive.MAX_BYTES:
                        raise ValueError('请选择非空的逐例 JSON 文件，最大 64 MiB')
                    name=urllib.parse.parse_qs(url.query).get('instance',[''])[0]
                    return self.reply(desk.history_scan(name,self.rfile.read(n)))
                if url.path=='/upload' and self.headers.get_content_type()=='application/octet-stream':
                    raw=urllib.parse.parse_qs(url.query).get('name',[''])[0]
                    additions.stem(raw,True)
                    if n<=0: raise ValueError('文件为空')
                    with tempfile.TemporaryDirectory(dir=desk.root,prefix='upload-') as tmp:
                        path=Path(tmp)/'incoming'
                        with path.open('wb') as dest:
                            while n:
                                part=self.rfile.read(min(n,1024*1024))
                                if not part: raise ValueError('文件传输中断')
                                n-=len(part)
                                dest.write(part)
                        return self.reply(desk.add({'names':[raw]},upload=path))
                if self.headers.get_content_type()!='application/json':
                    return self.reply(dict(ok=False,message='请求类型无效'),403)
                if not 0<n<=131072: raise ValueError('请求长度异常')
                data=json.loads(self.rfile.read(n))
                if not isinstance(data,dict): raise ValueError('格式错误')
                if self.path=='/history/scan': return self.reply(desk.history_scan(data.get('instance')))
                if self.path in ('/history/link','/history/unlink'):
                    return self.reply(desk.history_change(data,self.path.endswith('/unlink')))
                if self.path=='/add': return self.reply(desk.add(data))
                if self.path=='/choices': return self.reply(desk.choices())
                if self.path=='/preview': return self.reply(desk.preview(data))
                if self.path=='/probe': return self.reply(desk.probe(data))
                if self.path=='/detail': return self.reply(desk.detail(data))
                if self.path=='/start':
                    msg=desk.start(data)
                elif self.path=='/recheck':
                    msg=desk.recheck(data)
                elif self.path=='/stop':
                    desk.stop.set()
                    msg='当前任务返回后停止'
                else: return self.reply({},404)
                return self.reply(dict(ok=True,message=msg))
            except (ValueError,TypeError,OSError) as e:
                return self.reply(dict(ok=False,message=str(e)[:250]),400)
    with ThreadingHTTPServer(('127.0.0.1',port),Handler) as server:
        emit(f'请用浏览器打开 http://127.0.0.1:{port}/  ·  保持终端运行')
        try: server.serve_forever()
        except KeyboardInterrupt:
            desk.stop.set()
            emit('已停止接收新任务。')

def main():
    ap=argparse.ArgumentParser(description='C 改写 CP 与 D 改写 MIP 配对实验台')
    ap.add_argument('mode',choices=['web','doctor','test'],nargs='?',default='web')
    ap.add_argument('--port',type=int,default=8766)
    ap.add_argument('--work',type=Path,default=Path.home()/'Work')
    ap.add_argument('--data',type=Path)
    ap.add_argument('--history-dir',type=Path,action='append',default=[],
                    help='旧 runs、批次或单例目录，可多次指定')
    ap.add_argument('--tag',default='cd-v2')
    args=ap.parse_args()
    if not 1<=args.port<=65535: ap.error('端口无效')
    import re, highspy
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,70}',args.tag): ap.error('批次名请使用字母、数字、下划线或短横线')
    if highspy.Highs().version()!='1.16.1':
        raise ValueError('请使用上轮安装的 HiGHS 1.16.1，以免混用求解器版本。')
    if args.mode=='test':
        p=subprocess.run([sys.executable,'-EsB','-m','unittest','discover','-s',str(HERE),'-v'])
        if p.returncode: sys.exit(p.returncode)
    from selfcheck import demo
    demo()
    if args.mode=='test': return
    work=args.work.expanduser().resolve()
    data=(args.data or work/'data/miplib2017').expanduser().resolve()
    root=work/'mip-rewrite-runs'/args.tag
    root.mkdir(parents=True,exist_ok=True)
    with (root/'.lock').open('a') as lock:
        try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError: sys.exit('此批次已有工作台在运行。')
        emit(f'结果另存于 {root}')
        history_dirs=[p.expanduser().resolve() for p in args.history_dir]
        for path in history_dirs:
            if not path.is_dir():
                raise ValueError(f'历史目录不存在，--history-dir 应指定目录 {path}')
        desk=Desk(root,data,history_dirs)
        if args.mode=='doctor':
            emit('本机试跑清单为 '+(', '.join(desk.pilot()) or '空')+'。每个有可用输入的档位选 1 例。')
            for name, reason in desk.reason.items():
                emit(f'{name}  {reason}')
            return
        serve(desk,args.port)
if __name__=='__main__':
    try: main()
    except (ValueError,OSError,RuntimeError) as e: sys.exit(str(e))
