"""One explicit, non-persistent API check. Only allowlisted facts may leave this module."""

from http.client import HTTPException, IncompleteRead
import json
import socket
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from llm_client import LLMClient, LLMHTTPError, LLMRequestError, is_openai_url
from .generate import _read_object

_LIMIT = 65536
_PROMPT = [{'role': 'system', 'content': 'This is a connectivity test. Return only JSON.'},
           {'role': 'user', 'content': 'Reply with exactly {"ok":true}.'}]
_TYPES = ('application/json', 'application/problem+json', 'text/json', 'text/plain',
          'text/html', 'text/event-stream', 'application/x-ndjson', 'application/octet-stream')
_FIELDS = ('choices', 'output', 'output_text', 'error', 'data', 'code', 'message', 'result', 'status')
_ROUTE = {'chat': '/chat/completions', 'responses': '/responses'}
_SETTINGS = {
    'busy': ('正在测试连接', '请等当前测试结束再试。'),
    'missing_model': ('缺少模型名称', '请填写服务端实际部署的模型名。'),
    'missing_url': ('缺少接口地址', '请填写 HTTP(S) 接口前缀，通常以 /v1 结尾。'),
    'missing_key': ('缺少 OpenAI 密钥', '请在密钥框中填写 API Key，或在启动实验台前配置 OPENAI_API_KEY。'),
    'settings': ('连接设置不完整', '检查 HTTP(S) 地址、模型名、接口格式、密钥和推理选项。地址不能含账号、查询参数或片段。'),
    'endpoint': ('重复填写接口路径', '地址只填到服务前缀，例如 /v1。请去掉结尾的 /chat/completions 或 /responses。'),
    'timeout_setting': ('请求超时设置无效', '请在高级设置中填写大于等于 1 的秒数。'),
    'key': ('密钥格式错误', '请检查密钥，去掉 Bearer 前缀及空格。'),
}
_HTTP = {
    400: '检查模型名、协议和可选参数。可先恢复模型默认推理强度并关闭摘要。',
    401: '检查密钥和认证方式。当前客户端使用 Authorization Bearer。',
    403: '请确认当前账号的模型权限和网关访问策略。',
    404: '核对接口前缀、自动追加的路径和模型部署名。',
    405: '此路径不接受 POST，请核对接口文档中的生成地址。',
    407: '代理要求认证，请向管理员确认办公机的代理设置。',
    413: '连极小的测试请求也被拒绝，请检查网关大小限制和路由。',
    415: '服务未接受 application/json，请确认接口格式。',
    422: '请检查接口字段和模型支持的推理参数。',
    429: '请检查模型额度、并发及频率限制，稍后再试。',
    502: '网关未能从模型服务取得有效响应，请核对后端状态。',
    503: '服务暂时不可用，请检查模型部署状态。',
    504: '网关等待上游服务超时，请检查网关和模型服务耗时。'
}


def _result(code, title, hint, facts, status='error'):
    details = [{'label': label, 'value': str(value)} for label, value in facts]
    lines = [f'LLM4MOR · API 诊断 v1 · {code}', title, hint]
    lines.extend(f'{row["label"]}  {row["value"]}' for row in details)
    return dict(status=status, code=code, title=title, hint=hint, details=details, report='\n'.join(lines))


def invalid_settings(code):
    return _result(code, *_SETTINGS[code], [('HTTP 请求次数', 0)])


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _decode(raw, media):
    """Return (classification, parsed value, safe error position). No response excerpts."""
    if not raw.strip():
        return 'empty', None, ''
    if raw.startswith(b'\x1f\x8b'):
        return 'gzip', None, ''
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        return 'encoding', None, f'字节偏移 {exc.start}'
    head = text.lstrip('\ufeff \t\r\n').lower()
    if head.startswith(('data:', 'event:', ':')) or media == 'text/event-stream':
        return 'sse', None, ''
    if head.startswith(('<!doctype html', '<html', '<head', '<body')) or (media == 'text/html' and head.startswith('<')):
        return 'html', None, ''
    if text.startswith('\ufeff'):
        return 'bom', None, ''
    try:
        return 'json', json.loads(text), ''
    except json.JSONDecodeError as exc:
        pos = f'第 {exc.lineno} 行，第 {exc.colno} 列，字符偏移 {exc.pos}'
        if exc.msg == 'Extra data':
            return 'multiple', None, pos
        return ('syntax' if head.startswith(('{', '[')) else 'text'), None, pos
    except (RecursionError, ValueError):
        return 'syntax', None, ''


_FORMAT = {
    'empty': ('响应正文为空', '检查接口是否返回了空成功响应，或网关是否丢弃了正文。'),
    'html': ('收到 HTML 页面', '可能是登录页、代理提示或错误路由。请核对 API 地址和网关认证。'),
    'sse': ('收到 SSE 流式响应', '当前客户端需要单个 JSON 响应。请确认网关支持非流式输出，并检查 stream 参数。'),
    'multiple': ('JSON 后还有其他内容', '可能是逐行 JSON 或多个连续对象。请确认接口返回单个完整 JSON。'),
    'encoding': ('响应无法按 UTF-8 解码', '检查响应字符集、压缩方式和代理转换。'),
    'gzip': ('收到 gzip 压缩正文', '请确认网关能否返回未压缩的 UTF-8 JSON。'),
    'bom': ('JSON 带 UTF-8 BOM', '请让网关输出不带 BOM 的标准 JSON。'),
    'syntax': ('外层 JSON 解析失败', '请按解析位置检查网关的响应格式，或确认正文是否被截断。'),
    'text': ('收到非 JSON 文本', '核对接口地址和网关返回格式。当前客户端需要完整的 JSON 对象。'),
    'large': ('响应超过测试读取上限', '测试最多读取 64 KiB。请检查接口是否遵循极短回复要求。'),
    'truncated': ('响应中途断开', '已收到的正文不完整，请检查服务和代理超时。'),
    'shape': ('收到 JSON，回复结构不匹配', '对照响应结构检查 Chat Completions 和 Responses 选项，确认网关没有额外包装。'),
    'api_error': ('服务在 JSON 中报告错误', '请核对模型部署名、协议参数和权限。网关返回了错误对象。'),
    'incomplete': ('服务未给出完整回复', '请检查输出长度、推理配置或服务端拒绝状态。'),
}


class _Probe(LLMClient):
    """Reuse the real client payload, parser, auth and temperature fallback, with bounded reads."""

    def _post_once(self, url, payload):
        req = self._request(url, payload)
        self.attempts += 1
        if self.attempts > 1:
            self.facts.append(('兼容重试', 'HTTP 400 涉及 temperature，已移除此参数再试'))
        self.http = None
        self.kind = None
        self.data = None
        then = time.monotonic()
        try:
            response = build_opener(_NoRedirect).open(req, timeout=self.timeout)
        except HTTPError as exc:
            response = exc
        with response:
            self.http = response.code
            media = response.headers.get_content_type() if response.headers.get('Content-Type') else ''
            self.facts.extend([('HTTP 状态', self.http), ('收到响应头', f'{time.monotonic()-then:.3f} 秒'),
                               ('Content-Type', media if media in _TYPES else ('其他' if media else '未提供'))])
            raw = bytearray()
            # An event stream can remain open indefinitely without sending a first event.
            if media == 'text/event-stream':
                self.kind = 'sse'
            while not self.kind and len(raw) <= _LIMIT:
                if time.monotonic() - then >= self.timeout:
                    raise TimeoutError()
                try:
                    block = response.read1(_LIMIT + 1 - len(raw))
                except IncompleteRead:
                    self.kind = 'truncated'
                    break
                if not block:
                    if getattr(response, 'length', None):
                        self.kind = 'truncated'
                    break
                raw.extend(block)
                if raw.lstrip().startswith((b'data:', b'event:')):
                    self.kind = 'sse'
                    break
        if self.kind is None and len(raw) > _LIMIT:
            self.kind = 'large'
        position = ''
        if not self.kind:
            self.kind, self.data, position = _decode(bytes(raw), media)
        self.facts.extend([('已读字节', len(raw)), ('响应类型', self.kind)])
        if position:
            self.facts.append(('解析位置', position))
        if isinstance(self.data, dict):
            keys = [k for k in _FIELDS if k in self.data]
            self.facts.append(('已识别的顶层字段', ', '.join(keys) or '无'))
        elif self.kind == 'json':
            self.facts.append(('外层 JSON', '数组' if isinstance(self.data, list) else '标量或 null'))
        if self.http >= 300:
            # Only this keyword is needed by LLMClient's HTTP 400 compatibility retry.
            retry = self.http == 400 and 'temperature' in raw.decode('utf-8', 'replace')[:500]
            raise LLMHTTPError(self.http, 'temperature' if retry else '')
        if self.kind != 'json' or not isinstance(self.data, dict):
            raise LLMRequestError('Invalid response', retryable=False)
        return self.data

    def failure(self):
        if self.http and 300 <= self.http < 400:
            return 'redirect', '接口要求重定向', '为避免转发请求，测试未跟随跳转。请检查认证入口和最终 API 路径。'
        if self.http and self.http >= 400:
            hint = _HTTP.get(self.http, '请检查网关和模型服务状态。')
            return f'http_{self.http}', f'服务返回 HTTP {self.http}', hint
        if self.kind in _FORMAT:
            return self.kind, *_FORMAT[self.kind]
        data = self.data if isinstance(self.data, dict) else {}
        if data.get('error'):
            return 'api_error', *_FORMAT['api_error']
        choices = data.get('choices')
        item = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = item.get('message')
        output = data.get('output')
        for part in output if isinstance(output, list) else []:
            if not isinstance(part, dict) or part.get('type') != 'message':
                continue
            content = part.get('content')
            if part.get('status') == 'incomplete' or (isinstance(content, list) and any(
                    isinstance(c, dict) and c.get('type') == 'refusal' for c in content)):
                return 'incomplete', *_FORMAT['incomplete']
        if (data.get('status') == 'incomplete' or item.get('finish_reason') in ('length', 'content_filter')
                or isinstance(message, dict) and message.get('refusal')):
            return 'incomplete', *_FORMAT['incomplete']
        return 'shape', *_FORMAT['shape']

    def run(self):
        self.attempts = 0
        self.http = self.kind = self.data = None
        try:
            text = self.chat(_PROMPT, temperature=0)
        except LLMRequestError:
            return self.failure()
        except (OSError, HTTPException) as exc:
            if self.http and self.http >= 300:
                return self.failure()
            reason = exc.reason if isinstance(exc, URLError) else exc
            if isinstance(reason, ssl.SSLCertVerificationError):
                return 'certificate', '证书校验失败', '请核对服务域名、证书链和办公机信任的 CA。'
            if isinstance(reason, ssl.SSLError):
                return 'tls', 'TLS 握手失败', '检查 HTTPS 协议、端口和网关证书配置。'
            if isinstance(reason, socket.gaierror):
                return 'dns', '域名解析失败', '请核对服务或代理域名，确认办公机能使用相应 DNS。'
            if isinstance(reason, TimeoutError):
                return 'timeout', '请求超时', '请检查网关和模型响应耗时。测试每次请求的超时最多为 60 秒。'
            if isinstance(reason, ConnectionRefusedError):
                return 'refused', '连接被拒绝', '请检查服务是否启动、端口和代理配置。'
            return 'network', '连接失败或中断', '请检查服务地址、内网连通性和代理设置。'
        if not text.strip():
            return 'incomplete', *_FORMAT['incomplete']
        try:
            obj = _read_object(text)
        except (ValueError, RecursionError):
            return 'content', '接口可用，模型回复不是 JSON 对象', '外层 JSON 解析已通过。请确认模型能遵循结构化输出要求。'
        if obj.get('ok') is not True or len(obj) != 1:
            return 'unexpected', '接口可用，测试内容不符', '模型返回了 JSON 对象，但未严格按固定测试要求回复。'
        return 'ok', '连接测试通过', '已解析接口响应和固定 JSON 回复。可用内置 choice 验证完整重构。'


def diagnose(*, base, model, key, wire, effort, summary, timeout):
    try:
        address = urlsplit(base)
        _ = address.port
        base.encode('ascii')
    except (UnicodeError, ValueError):
        return invalid_settings('settings')
    if address.path.lower().rstrip('/').endswith(tuple(_ROUTE.values())):
        return invalid_settings('endpoint')
    if type(timeout) not in (int, float) or not 1 <= timeout <= 2147483647:
        return invalid_settings('timeout_setting')
    if key and (not key.isascii() or not key.isprintable() or any(c.isspace() for c in key)):
        return invalid_settings('key')
    client = _Probe(base, key, model, timeout=min(timeout, 60), wire_api=wire,
                    json_mode=is_openai_url(base), reasoning_effort=effort or None,
                    reasoning_summary=summary)
    client.facts = [('接口', 'Chat Completions' if wire == 'chat' else 'Responses'),
                    ('追加路径', 'POST ' + _ROUTE[wire]), ('协议', address.scheme.upper()),
                    ('Bearer 密钥', '已提供' if key else '未提供'),
                    ('stream', '未指定' if wire == 'chat' else 'false'),
                    ('推理强度', effort or '默认'), ('请求摘要', '是' if summary else '否'),
                    ('单次超时', f'{client.timeout:g} 秒')]
    start = time.monotonic()
    try:
        code, title, hint = client.run()
    except (ValueError, TypeError, OverflowError, AttributeError, RecursionError):
        # Never reflect urllib exceptions, submitted values or arbitrary upstream error strings.
        code, title, hint = 'protocol', '接口响应异常', '请检查接口地址和响应格式。'
    client.facts.extend([('HTTP 请求次数', client.attempts), ('总耗时', f'{time.monotonic()-start:.3f} 秒')])
    status = 'ok' if code == 'ok' else 'warning' if code in ('content', 'unexpected') else 'error'
    return _result(code, title, hint, client.facts, status)
