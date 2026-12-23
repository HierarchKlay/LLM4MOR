"""Read-only lookup of the final D model rejected by the previous source guard."""
import hashlib
import re
from engine import (LEGACY_GUARD_REASON, LEGACY_POLICY, GUARD_POLICY, GuardViolation,
                    guard_violation)
from mip_to_cp.generate import MODEL_LIMIT, validate_candidate, _read_object


def _read(root, name, rec, number, filename, limit):
    directory=rec['directory']
    if not isinstance(directory,str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]*',directory):
        raise ValueError('提交目录无效')
    path=root/'D'/name/directory/'input'/'llm'/f'attempt-{number:03d}'/filename
    if path.resolve()!=root.resolve()/path.relative_to(root) or not path.is_file():
        raise ValueError('原提交缺少候选或原始回复')
    with path.open(encoding='utf-8',newline='') as f:
        content=f.read(limit+1)
    if len(content)>limit:
        raise ValueError('原提交文件过长')
    return content


def explain_legacy_rejections(root,name,record):
    """Never infer an earlier attempt's keyword from the final published model."""
    for i,trial in enumerate(record.get('attempts',[]),1):
        if trial.get('attempt',i)!=i or trial.get('valid') or trial.get('highs_started'):
            continue
        issue=trial.get('guard_issue') or {}
        if issue.get('keyword') in ('predicate','function'):
            trial['failure_reason']=str(GuardViolation(issue['keyword'],issue.get('line'),issue.get('column')))
        elif trial.get('failure_reason')==LEGACY_GUARD_REASON:
            try:
                source=_read(root,name,record,i,'candidate.mzn',MODEL_LIMIT)
                violation=guard_violation(source.replace('\r\n','\n').replace('\r','\n'),historical=True)
            except (ValueError,OSError,RuntimeError,KeyError):
                continue
            if violation:
                trial.update(failure_reason=str(violation),guard_issue=violation.issue)


def eligible(rec):
    attempts=rec.get('attempts') or []
    if not attempts or rec.get('valid') is not False or rec.get('recheck'):
        return False
    trial=attempts[-1]
    return (trial.get('status')=='ERROR' and trial.get('valid') is False
            and not trial.get('highs_started')
            and (trial.get('guard_issue') or {}).get('keyword') in ('predicate','function'))


def load_candidate(root,case,rec,profile):
    """Only the frozen, previously returned final candidate. No caller-supplied code."""
    name=case['instance']
    if not eligible(rec):
        raise ValueError('仅能复检旧版因 predicate 或 function 被拦截的 D 末轮候选。')
    try:
        protocol=rec['protocol']
        policy=profile['policy']
        attempts=rec['attempts']
        i=len(attempts)
        last=attempts[-1]
        if (policy not in (LEGACY_POLICY,GUARD_POLICY) or rec['instance']!=name or rec['group']!='D'
                or rec['llm_model']!=profile['model'] or rec['wire']!=profile['wire']
                or any(rec[k]!=case[k] for k in ('source_sha256','dzn_sha256'))
                or protocol['context']!=profile['context']
                or any(protocol[k]!=v for k,v in policy.items() if k not in ('cohort_sha256','historical_routing'))
                or i>policy['max_repairs']+1 or last['attempt']!=i):
            raise ValueError('提交参数不一致')
        candidate=_read(root,name,rec,i,'candidate.mzn',MODEL_LIMIT)
        reply=_read(root,name,rec,i,'reply.txt',4_000_000)
        parsed=validate_candidate(_read_object(reply),sense=case['matrix']['sense'])
        violation=guard_violation(candidate.replace('\r\n','\n').replace('\r','\n'),historical=True)
        claim={k:parsed[k] for k in ('kind','mapping','justification')}
        if (not violation or violation.issue!=last['guard_issue'] or parsed['model']!=candidate
                or any(last[k]!=v for k,v in claim.items())):
            raise ValueError('旧候选和原始回复不一致')
        return dict(origin=dict(directory=rec['directory'],attempt=i,submission=rec.get('submission',1),
                                candidate_sha256=hashlib.sha256(candidate.encode()).hexdigest()),
                    prompt_sha256=protocol['prompt_sha256'],model=rec['llm_model'],wire=rec['wire'],
                    prior_attempts=attempts[:-1],claim=claim,text=candidate,
                    sampling=rec['sampling'],generation_seconds=last['generation_seconds'],
                    interaction=last.get('interaction') or {})
    except (ValueError,OSError,TypeError,KeyError,RuntimeError) as exc:
        raise ValueError('原提交的候选、回复或实验参数缺失或不一致。已保留原记录，可用「只重试失败项」重新生成。') from exc
