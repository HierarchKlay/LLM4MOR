"""Read one archived, public LLM exchange when the user opens its case details."""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
import stat


# Only named files written by the experiment are eligible. No user-supplied paths
# or file names recorded in model output or call metadata are followed.
_LIMIT = 1024 * 1024
_ATTEMPT = re.compile(r"attempt-([0-9]{3,8})")
_PROMPT = re.compile(r"prompt(?:-([2-9]|[1-9][0-9]))?\.json")
_PRIVATE_KEY = re.compile(
    r"(?i)(?:api[_ -]?key|authorization|password|secret|access[_ -]?token|encrypted_content|"
    r"reasoning|reasoning_content|chain_of_thought|hidden_reasoning|thinking|analysis)$")
_SECRET = re.compile(
    r"""(?ix)\bsk-[a-z0-9_*.-]{5,}|\bbearer\s+[^\s'",;]+|"""
    r"""(?:api[_ -]?key|authorization|password|secret|access[_ -]?token)["']?\s*[:=]\s*["']?[^\r\n"',}]+""")
_THINK = re.compile(r"(?is)<(think|thinking|analysis)>.*?(?:</\1>|\Z)")
_USAGE = ('input_tokens', 'output_tokens', 'cached_tokens', 'reasoning_tokens', 'total_tokens')


def _text(value):
    if not isinstance(value, str):
        return ''
    clean = _SECRET.sub('[已隐藏]', _THINK.sub('', value))
    # JSON can contain escaped lone surrogates that are invalid in UTF-8.
    return clean.encode('utf-8', 'replace').decode('utf-8')


def _clean(value, depth=0):
    if depth > 16:
        return '[嵌套过深]'
    if isinstance(value, dict):
        return {_text(k): _clean(v, depth+1) for k, v in value.items() if not _PRIVATE_KEY.search(k)}
    if isinstance(value, list):
        return [_clean(v, depth+1) for v in value]
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _read(path, notices, *, as_json=False, limit=_LIMIT):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('日志必须是当前实验目录中的普通文件')
    with path.open('rb') as stream:
        data = stream.read(limit+1)
    if len(data) > limit:
        notices.append(f'{path.name} 超过网页读取上限，请在本地查看。')
        return None
    text = data.decode('utf-8', errors='replace')
    if as_json:
        try:
            return json.loads(text)
        except (ValueError, RecursionError):
            notices.append(f'{path.name} 格式异常，已跳过。')
            return None
    return text


def _object(text):
    """Unpack JSON embedded in a message, preserving plain text for invalid replies."""
    if not isinstance(text, str):
        return _clean(text)
    body = _THINK.sub('', text).strip()
    if body.startswith('```') and body.endswith('```'):
        body = body.partition('\n')[2].removesuffix('```')
    try:
        value = json.loads(body)
    except (ValueError, RecursionError):
        return _text(text)
    return _clean(value)


def _messages(prompt):
    messages = []
    for item in prompt if isinstance(prompt, list) else []:
        if not isinstance(item, dict) or item.get('role') not in ('user', 'system', 'assistant'):
            continue
        content = _object(item.get('content'))
        if isinstance(content, dict):
            # The lookup tool and previous-attempt notes can each contain JSON strings.
            if 'result' in content:
                content['result'] = _object(content['result'])
            repair = content.get('repair')
            if isinstance(repair, dict):
                for k in ('previous_claim_and_mapping', 'previous_invalid_reply'):
                    if k in repair:
                        repair[k] = _object(repair[k])
        messages.append({'role': item['role'], 'content': content})
    return messages


def _number(n):
    if type(n) is int and 0 <= n <= 2**53-1:
        return n
    if type(n) is float and math.isfinite(n) and n >= 0:
        return n
    return None


def _metadata(calls, index):
    rows = calls.get('calls') if isinstance(calls, dict) else None
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or row.get('call') != index:
            continue
        usage = row.get('usage')
        retries = row.get('retries')
        return {
            **{k: _text(row.get(k)) for k in ('model', 'status', 'wire_api', 'reasoning_effort',
                                             'reasoning_summary', 'error')},
            'seconds': _number(row.get('seconds')), 'http_attempts': _number(row.get('http_attempts')),
            'retry_count': _number(row.get('retry_count')),
            'retry_wait_seconds': _number(row.get('retry_wait_seconds')),
            'retries': [{'reason': _text(item.get('reason')), 'wait_seconds': _number(item.get('wait_seconds'))}
                        for item in retries[:10] if isinstance(item, dict)] if isinstance(retries, list) else [],
            'summary_requested': row.get('summary_requested') is True,
            'usage': {k: _number(usage.get(k)) if isinstance(usage, dict) else None for k in _USAGE},
        }
    return None


def _index(params, key, allowed):
    raw = str(params.get(key, allowed[0]))
    if not re.fullmatch('[1-9][0-9]{0,7}', raw) or int(raw) not in allowed:
        raise ValueError('请选择存在的生成轮次和请求序号')
    return int(raw)


def read_trace(case_dir: Path, instance: str, params: dict) -> dict:
    """Return only the selected attempt/request, with a bounded local log preview."""
    if set(params) - {'attempt', 'request'}:
        raise ValueError('仅支持按轮次和请求序号查看日志')
    if case_dir.is_symlink():
        raise ValueError('实验目录不能是符号链接')
    notices = []
    report = _read(case_dir / 'report.json', notices, as_json=True, limit=8*_LIMIT)
    if not isinstance(report, dict) or report.get('instance') != instance:
        raise ValueError('算例与实验报告不匹配，或报告过大')
    root = case_dir / 'C-structured' / 'llm'
    if root.parent.is_symlink() or root.is_symlink():
        raise ValueError('模型目录不能是符号链接')
    attempts = []
    if root.is_dir():
        for folder in root.iterdir():
            m = _ATTEMPT.fullmatch(folder.name)
            if m and int(m[1]) > 0 and folder.name == f'attempt-{int(m[1]):03d}':
                if folder.is_symlink():
                    raise ValueError('轮次目录不能是符号链接')
                if folder.is_dir():
                    attempts.append(int(m[1]))
    if not attempts:
        return {'attempts': [], 'notices': ['此实验未保存在线请求日志。']}
    attempts.sort()
    attempt = _index(params, 'attempt', attempts)
    directory = root / f'attempt-{attempt:03d}'
    requests = sorted(int(m[1] or 1) for p in directory.iterdir()
                      if (m := _PROMPT.fullmatch(p.name))) or [1]
    request = _index(params, 'request', requests)
    prompt = 'prompt.json' if request == 1 else f'prompt-{request}.json'
    messages = _messages(_read(directory / prompt, notices, as_json=True))
    if not messages:
        notices.append('该次请求的消息未保存或无法读取。')
    metadata = _metadata(_read(directory / 'calls.json', notices, as_json=True), request)
    query = _read(directory / f'query-{request}.txt', notices)
    final = query is None and request == requests[-1]
    reply = _read(directory / 'reply.txt', notices) if final else query
    trial = {}
    rows = report.get('attempts')
    if isinstance(rows, list) and len(rows) >= attempt and isinstance(rows[attempt-1], dict):
        trial = rows[attempt-1]
    result = {
        'attempts': attempts, 'attempt': attempt, 'requests': requests, 'request': request,
        'messages': messages, 'call': metadata, 'reply': _object(reply), 'final': final,
        'model': _text(report.get('llm_model')), 'notices': notices,
    }
    if final:
        # Only a final response can yield a candidate. Do not leak later exchanges
        # into the view of an earlier tool query.
        claim = _read(directory / 'classification.json', notices, as_json=True)
        if not isinstance(claim, dict):
            claim = trial
        result['claim'] = {k: _text(claim.get(k)) for k in ('kind', 'justification', 'mapping')}
        result['candidate'] = _text(_read(directory / 'candidate.mzn', notices))
        result['verification'] = _text(trial.get('verification'))
        result['repair_requested'] = trial.get('repair_requested') is True
        result['diagnostic'] = _text(trial.get('failure_reason') or trial.get('verification_error')
                                     or trial.get('contradiction') or trial.get('diagnostic'))
    return result
