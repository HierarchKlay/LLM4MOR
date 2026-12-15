'use strict';

// Detached from the case list: searching for winners must never change the benchmark denominator.
const {analysisPanel,initAnalysis}=(()=>{
  const number=x=>x==null?'—':String(Number(x.toPrecision(5)));
  const pct=(n,total)=>total?(n*100/total).toFixed(1)+'%':'—';
  const option=(key,name)=>`<option value="${escapeHTML(key)}">${escapeHTML(name)}</option>`;
  const kindLabels={feasible_set:'可行集等价',optimality_only:'仅保最优'};
  const causeLabels={positive_gap:'相对 gap 非零',objective_conflict:'最优目标冲突',missing_time:'达标用时缺失',
    different_limits:'组间时限不同',no_checkpoint:'缺少完整末截点'};
  function analysisPanel(runId,rows) {
    const pairs=['AC','AB','BC'].filter(pair=>[...pair].every(k=>rows.some(r=>r[k])));
    if (!pairs.length) return '';
    const tiers=[...new Set(rows.flatMap(r=>[r.tier,r.subtier]).filter(Boolean))].sort();
    return `<details id="performanceAnalysis" data-run-id="${escapeHTML(runId)}" data-count="${rows.length}">
      <summary>性能分析 <small>SGM · Performance profile · 求解器统计</small></summary>
      <form class="bench-options">
        <label>对照组<select name="pair">${pairs.map(p=>option(p,p.split('').join(' / '))).join('')}</select></label>
        <label>计时范围<select name="clock">${option('solver','求解墙钟')}${option('route','含生成与修复')}</select></label>
        <label>优先级<select name="tier">${option('','全部优先级')}${tiers.map(t=>option(t,t)).join('')}</select></label>
        <label>改写类别<select name="kind">${option('','全部类别')}${Object.entries(kindLabels).map(([k,v])=>option(k,v)).join('')}</select></label>
        <label>平移量（秒）<input name="shift" required type="number" value="1" min="0.000001" max="1000000" step="any"></label>
      </form>
      <div class="bench-result"></div>
    </details>`;
  }
  function save(name,data,mime) {
    const a=document.createElement('a');
    a.href=URL.createObjectURL(new Blob([data],{type:mime+';charset=utf-8'}));
    a.download=name;
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }
  function csv(result) {
    const keys=[...result.pair];
    const columns=['instance','tier','kind','source','status','issue','cap_seconds','seed','workers',
      'generation_seconds','route_seconds','jobs'];
    const fields=['state','status','verification','objective','bound','seconds','ratio','wall_seconds',
      'limit_seconds','version','reused_from','jobs'];
    const rows=[['pair','clock','shift_seconds',...columns,...keys.flatMap(k=>fields.map(f=>k+'_'+f))]];
    for (const item of result.observations) {
      rows.push([result.pair,result.clock,result.shift_seconds,...columns.map(f=>item[f]),
        ...keys.flatMap(k=>fields.map(f=>item[k][f]))]);
    }
    function cell(value) {
      if (value==null) return '';
      if (typeof value==='number') return String(value);
      const s=String(value);
      const prefix=/^[\s\u0000-\u001f]*[=+@＝＋－＠-]|^[\t\r\n]/u.test(s) && !/^-\d+(?:\/\d+)?$/.test(s)?"'":'';
      return '"'+prefix+s.replace(/"/g,'""')+'"';
    }
    return '\ufeff'+rows.map(row=>row.map(cell).join(',')).join('\r\n');
  }
  function methodology(r) {
    const [left,right]=r.pair;
    const m=r.metrics;
    const counts=Object.entries(r.issues).map(([k,n])=>escapeHTML(causeLabels[k])+' '+n+' 例').join('，');
    const scope=r.clock==='route'?
      'A 保留原求解时间。C 含读取、转换、输入准备、模型生成和历轮求解，不含回验或枚举审计。每轮单独限时，路线不截断。':
      '求解墙钟包含各自的输入处理或 MiniZinc 展平。C 取最后一轮，未计生成与修复。';
    const cover=r.profile.series.map(s=>[escapeHTML(s.label),String(m[s.key].solved),
      ...[1,2,5,10].map(t=>pct(s.ratios.filter(x=>x<=t).length,r.total))]);
    return `<details class="bench-method"><summary>样本与计算口径</summary>
      ${table(['组别','达标数','τ = 1','τ ≤ 2','τ ≤ 5','τ ≤ 10'],cover)}
      <p>共同达标 ${r.matched} 例，仅 ${left} 达标 ${m[left].solved-r.matched} 例，仅 ${right} 达标 ${m[right].solved-r.matched} 例，双方均未计入 ${r.both_unsolved} 例。${counts?'未排名的原因包括'+counts+'。':''}</p>
      <p>达标要求末截点已证优、原解回验通过且用时有效。最优目标冲突时双方均不计入。未达标按无穷大处理，曲线分母保留全部已归档算例，包括缺失和失败。</p>
      <p>${scope}${r.sources.frozen_run?'本范围含冻结模型，本次生成用时记为零。':''}</p>
      <p>SGM = exp(平均 ln(t + s)) − s，s 为平移量，单位秒。配对要求双方达标且原目标相同。限时截断只取同一时限下有效且可比较的两组记录，达标时间封顶于时限，未证优计时限，错误和回验失败不计。</p>
      <p>分析筛选与下方算例表独立。按改写类别筛选时，未生成该类别的算例不在样本内。</p>
    </details>`;
  }
  function render(area,id,r) {
    const [l,h]=r.pair;
    const a=r.metrics[l], b=r.metrics[h];
    const q=x=>x==null?'—':number(x)+'×';
    const rows=[['同值证优',r.matched+' / '+r.total,number(a.paired_sgm),number(b.paired_sgm),q(r.paired_ratio)]];
    if (r.clock==='solver') rows.push(['限时截断'+(r.cap_seconds?' · '+number(r.cap_seconds)+' s':''),
        r.capped+' / '+r.total,number(a.capped_sgm),number(b.capped_sgm),q(r.capped_ratio)]);
    const warnings=[];
    if (!r.total) warnings.push('当前范围没有记录，请调整筛选。');
    else if (r.total===1) warnings.push('当前只有 1 例，曲线仅供检查流程。');
    if (r.total && !r.matched) warnings.push('没有双方同值证优的可计时配对。');
    if (r.mixed_limits) warnings.push('存在不同的时限，已停用合并截断统计。');
    if (r.issues.positive_gap) warnings.push('正容差实验不参加严格证优排名，也不会按超时计入截断统计。');
    if (r.issues.objective_conflict) warnings.push(`${r.issues.objective_conflict} 例最优目标冲突，双方均未排名。`);
    if (r.issues.missing_time || r.issues.no_checkpoint || r.issues.different_limits)
      warnings.push('有记录的计时或预算不完整，请查看样本口径。');
    if (r.kind) warnings.push('仅统计选定改写类别，生成失败可能已被筛掉。');
    const caption=[r.clock==='route'?'含生成与修复':'求解墙钟',r.tier||'全部优先级',kindLabels[r.kind]||'全部类别',
      r.sources.frozen_run?'冻结复测':''].filter(Boolean).join(' · ');
    area.innerHTML=`
      <div class="row apart bench-heading"><h3>平移几何平均时间 <small>SGM · 秒</small></h3>
        <div class="row"><button class="outlined" data-bench-csv>逐例 CSV</button><button class="outlined" data-bench-json>分析 JSON</button></div></div>
      ${warnings.length?`<p class="bench-warning">${warnings.join(' ')}</p>`:''}
      <div class="bench-sgm">${table(['样本','样本数 / 总数',a.label,b.label,l+' / '+h],rows)}</div>
      <p>平移量 ${number(r.shift_seconds)} 秒。比值大于 1 表示 ${h} 的 SGM 更低。${r.clock==='route'?'路线时间可能超过单轮时限，不计算截断 SGM。':''}</p>
      <div class="row apart bench-heading"><h3>Performance profile <small>Dolan–Moré</small></h3>
        <span>达标覆盖率　${l} ${pct(a.solved,r.total)}　${h} ${pct(b.solved,r.total)}</span></div>
      <p>曲线越靠左上越好。以每例最快的达标时间为基准，未达标记录保留在分母中。${r.pair.includes('C')?'C 的证优范围限于候选模型。':''}</p>
      <div data-profile></div>
      ${methodology(r)}
      ${diagnosticPanel(id,r.pair,r.tier,r.kind)}`;
    renderProfile(area.querySelector('[data-profile]'),{...r.profile,caption});
    const prefix=[id,r.pair,r.clock,r.tier,r.kind,'s'+r.shift_seconds].filter(Boolean).join('-');
    area.querySelector('[data-bench-csv]').onclick=()=>save(prefix+'.csv',csv(r),'text/csv');
    area.querySelector('[data-bench-json]').onclick=()=>save(prefix+'.json',
      JSON.stringify({run:id,...r},null,2),'application/json');
  }
  function initAnalysis(old) {
    const panel=$('performanceAnalysis');
    const form=panel.querySelector('form'), area=panel.querySelector('.bench-result');
    const fields=form.elements;
    if (old && old.dataset.runId===panel.dataset.runId) {
      // Polling must not undo the user's selection or reload a completed chart.
      if (old.dataset.count===panel.dataset.count && $('report').dataset.done==='no') {
        panel.replaceWith(old);
        return;
      }
      for (const el of fields) {
        const prior=old.querySelector('[name="'+el.name+'"]');
        if (prior) el.value=prior.value;
      }
    }
    let version=0, current='';
    async function refresh() {
      const seq=++version;
      const pair=fields.pair.value;
      fields.clock.disabled=pair!=='AC';
      if (fields.clock.disabled) fields.clock.value='solver';
      fields.kind.disabled=!pair.includes('C');
      if (fields.kind.disabled) fields.kind.value='';
      if (!panel.open) return;
      if (!form.reportValidity()) {area.textContent='请设置有效的正平移量。';current='';return;}
      const query=new URLSearchParams(new FormData(form)).toString();
      if (query===current) return;
      const restore=area.querySelector('.diagnostic-panel')?.open;
      const methods=area.querySelector('.bench-method')?.open;
      area.textContent='正在计算性能指标…';
      current='';
      try {
        const id=panel.dataset.runId;
        const r=await api(runPath(id)+'/analysis?'+query);
        if (seq!==version || !panel.isConnected) return;
        render(area,id,r);
        if (restore) area.querySelector('.diagnostic-panel').open=true;
        if (methods) area.querySelector('.bench-method').open=true;
        current=query;
      } catch (error) {
        if (seq===version) area.textContent=error.message;
      }
    }
    panel.ontoggle=refresh;
    form.onchange=refresh;
    form.onsubmit=e=>{e.preventDefault();refresh();};
    if (old?.open) panel.open=true;
    else refresh();
  }
  return {analysisPanel,initAnalysis};
})();
