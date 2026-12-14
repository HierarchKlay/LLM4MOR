'use strict';

function solverPanel(runId, instance) {
  return `<details class="solver-panel" data-run-id="${escapeHTML(runId)}" data-instance="${escapeHTML(instance)}">
    <summary>求解器统计</summary><div class="diag-content" aria-live="polite"></div></details>`;
}

function diagnosticPanel(runId, pair, tier='', kind='') {
  const query=new URLSearchParams({pair, tier, kind});
  return `<details class="diagnostic-panel" data-run-id="${escapeHTML(runId)}" data-query="${escapeHTML(query)}">
    <summary>求解器统计分布</summary><div class="diag-content" aria-live="polite"></div></details>`;
}

(() => {
  // Keep backend quantities in separate groups. All stored times are seconds
  // except CP-SAT's deterministic time, which is an internal effort counter.
  const sections=[
    {title:'用时（秒）', fields:{
      seconds:'求解墙钟', first_solution_seconds:'首次报解', solve_seconds:'后端求解',
      candidate_generation_seconds:'C · 生成合计', candidate_route_seconds:'C · 路线合计'
    }},
    {title:'输入与回验（秒）', fields:{
      input_seconds:'输入准备与读取', read_model_seconds:'其中模型读取',
      verification_seconds:'原解回验'
    }},
    {title:'HiGHS · MIP', keys:'A', fields:{
      mip_node_count:'分支定界节点', simplex_iteration_count:'单纯形迭代',
      mip_gap:'MIP 相对间隙', primal_dual_integral:'原始对偶积分',
      max_integrality_violation:'最大整数性违反', max_primal_infeasibility:'最大原始不可行度',
      highs_runtime_seconds:'HiGHS 运行时间（秒）'
    }},
    {title:'CP-SAT · 预处理与搜索', keys:'BC', fields:{
      initial_variables:'预处理前变量', presolved_variables:'预处理后变量',
      integers:'搜索整数变量', booleans:'搜索布尔变量', branches:'分支', conflicts:'冲突',
      propagations:'布尔传播', integer_propagations:'整数传播', restarts:'重启',
      lp_iterations:'LP 迭代', deterministic_time:'确定性时间', walltime:'CP-SAT 墙钟（秒）',
      gap_integral:'间隙积分'
    }},
    {title:'MiniZinc · 展开与输出', keys:'BC', fields:{
      flatten_seconds:'展开时间（秒）', flat_int_vars:'整数变量', flat_bool_vars:'布尔变量',
      flat_int_constraints:'整数约束', flat_bool_constraints:'布尔约束', n_solutions:'报告解数'
    }}
  ];
  const valid = v => Number.isFinite(v) && v>=0;
  const digits = new Intl.NumberFormat('zh-CN', {maximumSignificantDigits:6});
  function display(field,value) {
    if (!valid(value)) return '—';
    const percent=field==='mip_gap';
    const v=percent ? value*100 : value;
    const text=v>0 && v<1e-5 ? v.toExponential(3) :
      Number.isInteger(v) ? v.toLocaleString('zh-CN') : digits.format(v);
    return `<span title="${value}">${text}${percent?'%':''}</span>`;
  }
  // Linear interpolation between ordered observations at rank (N−1)p.
  function quantile(sorted,p) {
    const rank=(sorted.length-1)*p;
    const lo=Math.floor(rank), hi=Math.ceil(rank);
    return sorted[lo]+(rank-lo)*(sorted[hi]-sorted[lo]);
  }

  function sectionTable(section, keys, rows, batch) {
    const groups=keys.filter(k=>!section.keys || section.keys.includes(k));
    if (!groups.length) return '';
    const cells=[];
    for (const [field,label] of Object.entries(section.fields)) {
      const values=groups.map(k=>rows.map(row=>row.groups?.[k]?.[field]).filter(valid));
      if (!values.some(v=>v.length)) continue;
      const name=`<span title="${field}">${label}</span>`;
      if (batch) {
        values.forEach((series,i)=>{
          if (!series.length) return;
          series.sort((a,b)=>a-b);
          cells.push([name,groups[i],series.length,...[.5,.25,.75].map(p=>display(field,quantile(series,p)))]);
        });
      } else {
        cells.push([name,...values.map(v=>display(field,v[0]))]);
      }
    }
    if (!cells.length) return '';
    const fields=batch?['指标','组','N','中位数','Q1','Q3']:['指标',...groups];
    const content=table(fields,cells);
    return section===sections[0] ? `<h4>${section.title}</h4>${content}` :
      `<details><summary>${section.title}</summary>${content}</details>`;
  }

  function csvCell(value) {
    if (typeof value==='number') return valid(value)?String(value):'';
    let text=String(value??'');
    // Instance names and tiers come from external indexes.
    if (/^[\s\u0000-\u001f]*[=+\-@＝＋－＠]|^[\t\r\n]/u.test(text)) text="'"+text;
    return '"'+text.replaceAll('"','""')+'"';
  }
  function exportCSV(id,keys,rows) {
    const fields=sections.flatMap(s=>Object.keys(s.fields));
    const lines=[['instance','tier','group','reused_from','jobs',...fields]];
    for (const row of rows) {
      for (const k of keys) {
        const values=row.groups?.[k]||{};
        const origin=row.origins?.[k];
        lines.push([row.instance,row.tier,k,origin?.run_id,origin?.jobs ?? row.jobs,
          ...fields.map(f=>valid(values[f])?values[f]:null)]);
      }
    }
    const csv=lines.map(line=>line.map(csvCell).join(',')).join('\r\n');
    const url=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv;charset=utf-8'}));
    const link=document.createElement('a');
    link.href=url;
    link.download=id+'-'+keys.join('')+'-solver-stats.csv';
    link.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  }

  function render(area,runId,{keys,rows},batch) {
    const groups=keys.filter(k=>['A','B','C'].includes(k));
    const tables=sections.map(s=>sectionTable(s,groups,rows,batch)).join('');
    if (!tables) {
      area.textContent='没有可用的求解统计。请检查原始报告和求解日志是否保留。';
      return;
    }
    const scope=batch ? `当前范围共 ${rows.length} 例。N 为各指标有效记录数，含有记录的失败和未解算例。Q1、Q3 为线性插值的 25% 和 75% 分位数。` : '';
    const route=groups.includes('C')?'C 的生成和路线合计包含本次各轮开销，复用模型时生成耗时记为零。':'';
    const mip=groups.includes('A');
    const cp=groups.some(k=>k!=='A');
    const notes=[
      '仅展示有记录的指标，缺失值不补零。各阶段计时可能重叠。',
      mip && !rows.some(row=>valid(row.groups?.A?.highs_runtime_seconds) || valid(row.groups?.A?.mip_node_count)) &&
        '未找到 HiGHS 内部统计，旧实验可能没有保存。',
      mip && batch && 'MIP 间隙在 CSV 中保留原比例。',
      mip && cp && 'HiGHS 节点与 CP-SAT 分支的定义不同。',
      cp && 'CP-SAT 的确定性时间是内部度量，并行搜索计数取自响应摘要，可能只覆盖部分线程。'
    ].filter(Boolean);
    area.innerHTML=`<div class="diag-toolbar">
      <p>${scope}各组取最后一轮求解。${route}</p>
      ${batch?'<button type="button" class="outlined" data-diag-csv>导出求解统计 CSV</button>':''}
      </div>${tables}<p>${notes.join('')}</p>`;
    if (batch) area.querySelector('[data-diag-csv]').onclick=()=>exportCSV(runId,groups,rows);
  }

  document.addEventListener('toggle',async event=>{
    const panel=event.target;
    if (!panel.matches?.('details.solver-panel, details.diagnostic-panel') || !panel.open) return;
    const area=panel.querySelector('.diag-content');
    if (area.dataset.loaded) return;
    const {runId,instance,query}=panel.dataset;
    const batch=panel.classList.contains('diagnostic-panel');
    const path=batch?'/stats?'+query:'/cases/'+encodeURIComponent(instance)+'/stats';
    area.dataset.loaded='1';
    area.textContent='正在读取求解统计…';
    try {
      render(area,runId,await api(runPath(runId)+path),batch);
    } catch (error) {
      delete area.dataset.loaded;
      area.textContent=error.message;
    }
  },true);
})();
