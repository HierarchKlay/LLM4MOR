'use strict';

// The parent page renders this in either a single report or the batch case dialog.
// Opening the disclosure is the only action that reads the archived exchanges.
function tracePanel(report, runId) {
  if (!runId || !report.groups?.C || report.replay ||
      (report.candidate_source && report.candidate_source !== 'live_llm')) return '';
  return `<details class="trace-panel" data-run-id="${escapeHTML(runId)}" data-instance="${escapeHTML(report.instance)}">
    <summary>LLM 输入与输出 <small>按轮次查看</small></summary>
    <div class="trace-content" aria-live="polite"></div></details>`;
}

(() => {
  const pretty = value => typeof value==='string' ? value : JSON.stringify(value,null,2);
  const excerpt = (name, value, open=false) => value==null || value==='' ? '' :
    `<details ${open?'open':''}><summary>${escapeHTML(name)}</summary><pre>${escapeHTML(pretty(value))}</pre></details>`;
  const note = text => text ? `<p>${escapeHTML(text)}</p>` : '';
  const section = (title,body,open=false) => body ?
    `<details class="trace-section" ${open?'open':''}><summary>${escapeHTML(title)}</summary>${body}</details>` : '';

  function taskView(task) {
    const repair=task.repair;
    const matrix=task.summary;
    const data=task.instance_data;
    const attachments=task.supplemental_evidence;
    const fields=[];
    if (repair) {
      fields.push(excerpt('本轮收到的修复反馈',repair.diagnostic,true),
        excerpt('上一轮模型',repair.current_candidate),
        excerpt('上一轮保证范围和映射',repair.previous_claim_and_mapping),
        excerpt('上一轮无效回复',repair.previous_invalid_reply));
    }
    if (matrix?.n_variables!=null) {
      fields.push(note(`${fmt(matrix.n_variables)} 个变量 · ${fmt(matrix.n_constraints)} 条约束 · ${fmt(matrix.n_nonzeros)} 个非零元`));
    }
    fields.push(excerpt('矩阵结构与样本',matrix),excerpt('线性模型 · MiniZinc',task.canonical_model));
    if (data?.bytes!=null) {
      const coverage = data.coverage==='complete' ? '完整' : data.prefix ? '部分' : '仅结构摘要';
      fields.push(note(`DZN 输入范围 · ${coverage}，原文件 ${fmt(data.bytes)} 字节`));
    }
    fields.push(excerpt('实例数据 · DZN',data?.text ?? data?.prefix ?? (data?.bytes==null ? data : null)));
    if (Array.isArray(attachments?.files)) {
      for (const file of attachments.files) {
        const clipped=file?.received_chars > file?.text?.length;
        fields.push(excerpt('附件 · '+(file?.source||'未命名')+(clipped?'（摘录）':''),file?.text));
      }
      if (attachments.omitted_files) fields.push(note(`另有 ${fmt(attachments.omitted_files)} 份附件未发送。`));
    } else {
      fields.push(excerpt('附加资料',attachments));
    }
    fields.push(excerpt('模型可用的矩阵查询',task.lookup));
    return fields.join('');
  }

  function inputs(messages) {
    let query=0;
    const history=[];
    const initial=[];
    for (const {role,content} of messages) {
      if (role==='system') initial.push(excerpt('系统提示词',content));
      else if (role==='assistant') history.push(excerpt(`第 ${++query} 次查询 · 模型请求`,content?.query ?? content));
      else if (content?.result!=null) {
        history.push(excerpt(`第 ${query} 次查询 · 返回给模型的内容`,content,query===Math.floor((messages.length-2)/2)));
      } else if (content?.canonical_model || content?.instance_data) {
        initial.push(taskView(content));
      } else initial.push(excerpt('用户输入',content));
    }
    return section('本次请求中的查询记录', history.join(''), true) +
      section('发送给模型的资料', initial.join(''),!history.length);
  }

  function output(log) {
    const reply=log.reply;
    const claim=log.claim;
    const query=reply?.query;
    const canStep=log.requests.includes(log.request+1);
    const pieces=[];
    if (query) {
      pieces.push(excerpt('模型申请的矩阵查询',query,true));
      if (canStep) pieces.push('<button type="button" class="link" data-trace-next>查看下一次请求与查询结果 →</button>');
    } else {
      pieces.push(note(claim?.kind ? '模型声明 · '+claim.kind : ''),
        excerpt('改写理由',claim?.justification||reply?.justification,true),
        excerpt('解映射',claim?.mapping||reply?.mapping),
        excerpt('候选模型 · MiniZinc',log.candidate||reply?.model));
    }
    pieces.push(excerpt('模型回复正文',reply));
    if (reply==null) pieces.push(note('没有保存本次回复。'));
    if (log.verification) pieces.push(note('原解回验 · '+log.verification+(log.repair_requested?' · 已请求下一轮修复':'')));
    if (log.diagnostic) pieces.push(excerpt('本轮诊断',log.diagnostic,true));
    if (log.call?.error) pieces.push(note(log.call.error));
    return section('模型返回与回验',pieces.join(''),true);
  }

  function stats(log) {
    const call=log.call;
    const model=call?.model||log.model||'模型未记录';
    if (!call) return note(model+' · 本次没有单次用时及 Token 记录。');
    const usage=call.usage;
    const info=[model, call.wire_api, seconds(call.seconds), fmt(usage.total_tokens)+' Token'];
    if (call.retry_count>0) info.push(`自动重试 ${fmt(call.retry_count)} 次，等待 ${seconds(call.retry_wait_seconds)}`);
    const details=[`输入 ${fmt(usage.input_tokens)}（含缓存 ${fmt(usage.cached_tokens)}）`,
      `输出 ${fmt(usage.output_tokens)}（含推理 ${fmt(usage.reasoning_tokens)}）`,
      `HTTP 请求次数 ${fmt(call.http_attempts)}`];
    if (call.reasoning_effort) details.push('推理强度 '+call.reasoning_effort);
    if (call.summary_requested && !call.reasoning_summary) details.push('接口未返回摘要');
    const retries=Array.isArray(call.retries)?call.retries.map((item,i)=>{
      const label={timeout:'请求超时',connection:'连接中断',invalid_json:'接口响应解析失败',
        api_error:'模型服务临时错误',protocol:'接口回复异常'};
      const reason=Object.hasOwn(label,item.reason)?label[item.reason]:String(item.reason || '临时错误').replace(/^http_(\d+)$/,'HTTP $1');
      return note(`重试 ${i+1} · ${reason} · 等待 ${seconds(item.wait_seconds)}`);
    }).join(''):'';
    return note(info.filter(Boolean).join(' · ')) + section('调用统计',note(details.join(' · '))+retries) +
      excerpt('接口公开的推理摘要',call.reasoning_summary);
  }

  function render(log) {
    const notices=log.notices.map(note).join('');
    if (!log.attempts.length) return notices;
    const options=(values,active,suffix) => values.map(n=>
      `<option value="${n}" ${n===active?'selected':''}>第 ${n} ${suffix}</option>`).join('');
    return `<div class="trace-choose">
      <label>生成轮次<select data-trace-attempt>${options(log.attempts,log.attempt,'轮')}</select></label>
      <label>模型请求<select data-trace-request>${options(log.requests,log.request,'次请求')}</select></label>
      </div>${stats(log)}${notices}${inputs(log.messages)}${output(log)}`;
  }

  async function load(panel,attempt,request) {
    const area=panel.querySelector('.trace-content');
    const {runId,instance}=panel.dataset;
    const params=new URLSearchParams();
    if (attempt) params.set('attempt',attempt);
    if (request) params.set('request',request);
    area.textContent='正在读取本地日志…';
    try {
      const log=await api(runPath(runId)+'/cases/'+encodeURIComponent(instance)+'/trace?'+params);
      area.innerHTML=render(log);
    } catch (e) {
      area.textContent=e.message;
    }
  }
  document.addEventListener('toggle',event=>{
    const panel=event.target;
    if (panel.matches?.('details.trace-panel') && panel.open) load(panel);
  },true);
  document.addEventListener('change',event=>{
    const panel=event.target.closest('.trace-panel');
    if (!panel) return;
    const request=event.target.matches('[data-trace-request]') ? event.target.value : null;
    load(panel,panel.querySelector('[data-trace-attempt]').value,request);
  });
  document.addEventListener('click',event=>{
    if (!event.target.matches('[data-trace-next]')) return;
    const panel=event.target.closest('.trace-panel');
    load(panel,panel.querySelector('[data-trace-attempt]').value,
      Number(panel.querySelector('[data-trace-request]').value)+1);
  });
})();
