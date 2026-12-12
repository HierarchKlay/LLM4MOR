"""One-way, post-run lesson cards. The only data source is one completed report."""

from __future__ import annotations

import html
import json
import math
from pathlib import Path
import re
import tempfile


# These are review questions, never instructions for the experiment's model.
_ADVICE = {
    'repaired': '修复后返回解通过回验。对照前后两轮，分别检查投影表达式、约束和目标变化，避免把偶然通过当成通用修复。',
    'request': '先核查接口、模型权限和请求限制。请求失败不能用来评价 CP 建模质量。',
    'generation': '复查返回格式、原始列数组 x 以及目标声明，再判断是否需要调整重构。',
    'execution': '用当轮的模型和数据复现错误，先区分编译、求解器安装和运行错误。',
    'projection_row': '从违反的原始行反查对应的 x，逐项检查索引、互补关系和约束覆盖范围。',
    'projection_domain': '按 MPS 的列顺序逐一核对投影长度、整数性和变量上下界。',
    'objective': '用恢复出的原变量重算目标，核对优化方向、目标常数、缩放倍数和辅助变量。',
    'checker': '分别查看精确回验和官方检查器记录，核对原列名与解文件格式。',
    'projection': '核对 x 的原始列顺序、分支和辅助变量取值，尝试构造最小反例。',
    'channel': '若用布尔表达式恢复指示量，请核对等号方向、否定分支和索引起点。只有在确认每组恰选一个时，才能省略空选项。',
    'conflict': '检查是否删去了原可行解，复核支配、对称性和目标界的证明。',
    'audit': '根据枚举反例检查两个方向的可行性要求及同一投影下的目标一致性。',
    'reference_conflict': '赛后参考值存在矛盾，需复查实例匹配、目标和保优论证。',
    'unresolved': '本次没有可回验解。分开检查展平、搜索和时间预算，保留未决状态。',
    'unchanged': '本轮模型文本与线性基线相同，不能把性能差异归因于建模改写。',
    'overhead': '检查 LLM 生成、失败重试和预处理用时。分开评估一次性求解和同一模型重复使用时的收益。',
    'optimality_only': '逐项证明删去的选择均有不劣的保留代表，并核对多条剪枝联合使用时的保优性。',
    'feasible_set': '检查任一原可行解能否扩展为候选解，同时核对反向投影和目标。',
    'choice': '复用选择变量前，确认恰选一个或保留空选项，并检查原指示变量的所有其他用途。',
    'cardinality': '将固定配额行改写为计数时，检查上下界相等、各系数为 1 且变量为二元。计数须保留重复列的出现次数。',
    'identity': '若直接输出原变量 x，请核对列序与变量域。保持原变量本身不能证明替换的约束等价。',
    'scheduling': '复用排程约束前，逐项确认活动可选性、连续性、日历和各时段资源容量。',
    'circuit': '区分单回路与多个子环，核对可选节点和起终点。',
    'all_different': '检查任意两个实体能否共享同一标签，特别是表示空闲的值。',
}
_OUTCOMES = {
    'C_faster': '双方在预算内证优且原目标一致，C 最后一轮求解较快。',
    'A_faster': '双方在预算内证优且原目标一致，A 求解较快。',
    'tie': '双方在预算内证优且原目标一致，求解用时相同。',
    'C_only_optimal': '仅 C 在预算内证明候选模型最优，不计算配对加速比。',
    'A_only_optimal': '仅 A 在预算内证优，不计算配对加速比。',
    'neither_optimal': '双方均未在预算内证优。',
    'excluded': '本例未通过配对条件，不作速度判断。',
    'unavailable': '没有可用的 A/C 配对结论。',
}
_PRIVATE = re.compile(
    r'(?i)sk-[\w-]{5,}|bearer\s+|authorization|api[ _-]?key|access[ _-]?token|'
    r'(?:token|secret|password|密钥|令牌|\bkey)[\s"\x27]*[:=]|https?://|'
    r'\bsolve\s+(?:satisfy|minimize|maximize)\b|["\x27](?:messages|prompt|model)["\x27]\s*:'
)
_REQUEST = re.compile(
    r'LLM (?:API|network|request)|Responses (?:API|reply|message|output)|'
    r'Invalid LLM reply|API key|Chat Completions returned', re.I)


def _text(value, limit=480):
    """Bound free text and omit suspected credentials, API bodies and embedded model code."""
    if not isinstance(value, str):
        return ''
    if _PRIVATE.search(value):
        return '〔已省略敏感内容或代码〕'
    line = ' '.join(value.split())
    return line[:limit] + ('…' if len(line) > limit else '')


def _number(value):
    return value if type(value) in (float, int) and math.isfinite(value) else None


def _failed(trial):
    return (trial['verification'] == 'FAIL' or trial['status'] == 'ERROR' or
            bool(set(trial['tags']).intersection({'conflict', 'audit', 'reference_conflict'})))


def _attempt(run, i, previous):
    audit = run.get('audit', {})
    reference = run.get('reference_comparison', {})
    message = run.get('failure_reason') or run.get('contradiction') or run.get('verification_error')
    if not message and audit.get('status') == 'FAIL':
        message = audit.get('diagnostic')
    message = message or run.get('diagnostic') or ''
    tags = []
    if run.get('contradiction'):
        tags.append('conflict')
    if audit.get('status') == 'FAIL':
        tags.append('audit')
    if reference.get('status') == 'CONTRADICTION':
        tags.append('reference_conflict')
    if run.get('verification') == 'FAIL':
        error = str(run.get('verification_error') or message).lower()
        if 'original row' in error:
            tags.append('projection_row')
        elif 'original variables' in error or 'integer value' in error:
            tags.append('projection_domain')
        elif 'objective' in error:
            tags.append('objective')
        elif 'checker' in error:
            tags.append('checker')
        else:
            tags.append('projection')
    if run.get('status') == 'ERROR':
        if _REQUEST.search(message):
            tags.append('request')
            message = '模型服务请求或响应异常，已省略接口详情。'
        else:
            tags.append('execution' if run.get('model_sha256') else 'generation')
    if run.get('status') == 'UNKNOWN':
        tags.append('unresolved')
    if run.get('model_changed') is False:
        tags.append('unchanged')
    kind = run.get('kind')
    if kind in ('optimality_only', 'feasible_set'):
        tags.append(kind)
    notes = _text(run.get('justification'), 800)
    mapping = _text(run.get('mapping'))
    # The candidate's prose suggests topics for review, it does not prove a transformation.
    for tag, pattern in (('choice', r'one[ -]?hot|exactly[ -]?one|恰选|独热'),
                         ('cardinality', r'fixed[ -]total|meeting quota|cardinality|固定配额'),
                         ('identity', r'\bidentity\b|恒等映射'),
                         ('channel', r'bool2int|指示量'),
                         ('scheduling', r'\b(?:cumulative|disjunctive)\b|排程'),
                         ('all_different', r'all[ _-]?different|全异'),
                         ('circuit', r'\b(?:sub)?circuit\b|单回路')):
        if re.search(pattern, notes + ' ' + mapping, re.I):
            tags.append(tag)
    digest = run.get('model_sha256') or ''
    card = dict(attempt=i, status=_text(run.get('status')), kind=_text(kind),
                verification=_text(run.get('verification')), diagnostic=_text(message),
                audit=_text(audit.get('status')), reference=_text(reference.get('status')),
                model_sha256=digest if re.fullmatch('[a-f0-9]{64}', digest) else None,
                repair_requested=run.get('repair_requested') is True,
                justification=notes, mapping=mapping, tags=tags, change='')
    if previous:
        changes = []
        if _failed(previous) and card['verification'] == 'PASS' and not _failed(card):
            tags.append('repaired')
        if previous['model_sha256'] and card['model_sha256']:
            changes.append('模型文本' + ('有变化' if previous['model_sha256'] != card['model_sha256'] else '相同'))
        for key, label in (('mapping', '映射说明'), ('justification', '改写理由'), ('kind', '保证范围')):
            if previous[key] != card[key]:
                changes.append(label + '有变化')
        for key, label in (('status', '求解状态'), ('verification', '原解回验'), ('audit', '审计')):
            if previous[key] != card[key]:
                changes.append(f"{label}从 {previous[key] or '无记录'} 变为 {card[key] or '无记录'}")
        card['change'] = '，'.join(changes) or '已记录字段未见变化'
    return card


def build_lessons(report: dict) -> dict:
    """Build a deterministic human-review draft without reading files or calling a model."""
    groups = report.get('groups', {})
    attempts = []
    for i, run in enumerate(report.get('attempts') or ([groups['C']] if 'C' in groups else []), 1):
        attempts.append(_attempt(run, i, attempts[-1] if attempts else None))
    tags = list(dict.fromkeys(tag for trial in attempts for tag in trial['tags']))
    primary = report.get('primary_comparison', {})
    outcome = primary.get('outcome', 'unavailable')
    if attempts and _failed(attempts[-1]):
        outcome = 'excluded'
    elif outcome not in _OUTCOMES:
        outcome = 'unavailable'
    comparison = {'outcome': outcome, 'candidate_route_seconds': _number(primary.get('candidate_route_seconds'))}
    for key in ('A_over_C_wall_time', 'A_over_C_route_time'):
        comparison[key] = _number(primary.get(key)) if outcome in ('A_faster', 'C_faster', 'tie') else None
    for name in ('A', 'C'):
        if name in groups:
            run = groups[name]
            value = str(run.get('original_objective'))
            comparison[name] = dict(status=_text(run.get('status')), verification=_text(run.get('verification')),
                                    original_objective=value if re.fullmatch(r'-?\d+(?:/\d+)?', value) else None,
                                    seconds=_number(run.get('seconds')))
    if not attempts:
        summary = '本次没有 C 组候选，未提取重构经验。'
    else:
        last = attempts[-1]
        if _failed(last):
            summary = '最终候选有错误或验证矛盾，需检查后再评估。'
        elif last['verification'] == 'PASS':
            summary = '最终投影通过原解回验。单个解通过不能证明模型保优或等价。'
        else:
            summary = '最终候选没有可回验的赋值。'
        summary += _OUTCOMES[outcome]
        route = comparison['A_over_C_route_time']
        if outcome == 'C_faster' and route is not None:
            if route > 1:
                summary += '计入本次转换、生成和各轮求解后，C 仍较快。'
            else:
                tags.append('overhead')
                summary += '计入本次转换、生成和各轮求解后，C 的用时优势消失。'
        if report.get('candidate_source') == 'frozen_run':
            summary += '本次复用历史模型，路线耗时不含最初生成时间。'
    policy = report.get('protocol', {})
    digest = policy.get('system_prompt_sha256') or ''
    provenance = dict(model=_text(report.get('llm_model') or report.get('replay', {}).get('llm_model')),
                      seconds=_number(policy.get('seconds')), workers=_number(policy.get('workers')),
                      seed=_number(policy.get('seed')), input_mode=_text(report.get('input_mode')),
                      system_prompt_sha256=digest if re.fullmatch('[a-f0-9]{64}', digest) else None)
    return dict(artifact_type='mipcp_postrun_lessons', schema_version=1,
                instance=_text(report.get('instance')), review_status='pending',
                candidate_source=_text(report.get('candidate_source')), status=_text(report.get('status')),
                summary=summary, tags=tags, attempts=attempts, comparison=comparison, provenance=provenance,
                recommendations=[_ADVICE[tag] for tag in tags])


def _markdown(card):
    def literal(value):
        # Use code spans for one-line excerpts from untrusted model output.
        return '`' + html.escape(value.replace('`', 'ˋ'), quote=False) + '`'

    lines = [f"# {literal(card['instance'])} 重构经验", '<!-- mipcp_postrun_lessons -->', '',
             '待人工复核。资料仅供赛后分析，以下说明来自候选模型，未经独立论证。', '', card['summary']]
    pair = card['comparison']
    for key in ('A', 'C'):
        if key in pair:
            run = pair[key]
            seconds = f"{run['seconds']:.5g}" if run['seconds'] is not None else '—'
            lines += ['', f"{key} 组 {literal(run['status'])}，原目标 {run['original_objective'] or '—'}，"
                          f"求解时间 {seconds} 秒。"]
    for name, key in (('A/C 求解用时比', 'A_over_C_wall_time'), ('A/C 路线用时比', 'A_over_C_route_time')):
        if pair[key] is not None:
            lines += ['', f'{name}为 {pair[key]:.4g}，大于 1 表示 C 更快。']
    for trial in card['attempts']:
        lines += ['', f"## 第 {trial['attempt']} 轮", '',
                  f"求解 {literal(trial['status'])}，原解回验 {literal(trial['verification'])}。"]
        for key, title in (('change', '相对上一轮'), ('kind', '声明'), ('justification', '建模理由摘录'),
                           ('mapping', '投影说明摘录'), ('diagnostic', '诊断摘录'),
                           ('audit', '小域审计'), ('reference', '参考值核对')):
            if trial[key]:
                lines += ['', f"{title} {literal(trial[key])}"]
        if trial['repair_requested']:
            lines += ['', '本轮触发了修复请求。']
    if card['recommendations']:
        lines += ['', '## 后续复核建议', '']
        lines += ['- ' + note for note in card['recommendations']]
    return '\n'.join(lines) + '\n'


def archive_lessons(report: dict, output: Path) -> dict:
    """Write a report-derived JSON card and Markdown view under this case's output."""
    card = build_lessons(report)
    folder = Path(output) / 'lessons'
    if folder.is_symlink():
        raise OSError('经验目录不能是符号链接')
    folder.mkdir(exist_ok=True)
    payload = json.dumps(card, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    for name, body in (('lessons.json', payload), ('README.md', _markdown(card))):
        tmp = tempfile.NamedTemporaryFile('w', dir=folder, delete=False, encoding='utf-8')
        path = Path(tmp.name)
        try:
            with tmp:
                tmp.write(body)
            path.replace(folder / name)
        finally:
            path.unlink(missing_ok=True)
    return card
