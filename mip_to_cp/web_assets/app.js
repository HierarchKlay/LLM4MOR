
'use strict';

const $ = id => document.getElementById(id);
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, char => (
  {'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[char]
));
const fmt = value => value == null ? '—' : Number(value).toLocaleString('zh-CN');
const seconds = value => value == null ? '—' : `${Number(value).toFixed(2)} s`;
const paths = ['index','instances','models','solu'];
const pageSize = 8;
const state = {
  scope:'benchmark', mode:'live', rows:[], paths:{}, tiers:{}, filteredTiers:[],
  selected:new Set(), page:0, runs:[], runId:null, active:null, pending:false,
  report:null, generation:0, poll:null, replayNames:null, error:''
};
const icons = {
  book:'M12 6C8 4 5 4 2 5v14c3-1 6-1 10 1 4-2 7-2 10-1V5c-3-1-6-1-10 1v14',
  grid:'M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z',
  history:'M3 11a9 9 0 1 1 2 7M3 4v7h6M12 7v5l3 2',
  folder:'M3 5h7l2 2h9v13H3zM3 10h18',
  search:'M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0M16 16l5 5',
  filter:'M4 6h16M7 12h10M10 18h4',
  down:'M6 9l6 6 6-6',left:'M15 6l-6 6 6 6',right:'M9 6l6 6-6 6',
  plug:'M8 4v6m8-6v6M5 10h14M7 10v3a5 5 0 0 0 10 0v-3M12 18v3',
  sliders:'M3 7h6m4 0h8M3 17h11m4 0h3M9 5h4v4H9zM14 15h4v4h-4z',
  play:'M7 4l13 8-13 8z',refresh:'M4 11a8 8 0 0 1 14-5l3 4M21 4v6h-6M20 13a8 8 0 0 1-14 5l-3-4M3 20v-6h6'
};
for (const icon of document.querySelectorAll('[data-icon]')) {
  icon.innerHTML = `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icons[icon.dataset.icon]}"/></svg>`;
}
async function api(path, data) {
  const options = data === undefined ? {} : {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
  };
  const response = await fetch('/api/' + path, options);
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || `HTTP ${response.status}`);
  return result;
}
let notice;
function showError(error) {
  $('toast').textContent = error.message || String(error);
  $('toast').hidden = false;
  clearTimeout(notice);
  notice = setTimeout(() => { $('toast').hidden = true; }, 6000);
}
function switchControl(id, value) {
  for (const item of $(id).querySelectorAll('button')) {
    item.classList.toggle('on', item.dataset.value === value);
    item.setAttribute('aria-pressed', item.dataset.value === value);
  }
}
function filtered() {
  const search = $('search').value.toLowerCase().trim();
  return state.rows.filter(row =>
    (!state.filteredTiers.length || state.filteredTiers.includes(row.subtier)) &&
    (!search || `${row.instance} ${row.description}`.toLowerCase().includes(search)));
}
function selectable(row) {
  if (!row.available) return false;
  return state.mode !== 'replay' || state.replayNames?.has(row.instance);
}
function sourceLabels(row) {
  const labels = [];
  if (row.has_ampl) labels.push('AMPL');
  else if (row.tier === 'P2') labels.push('源码');
  if (row.has_instance_data) labels.push('数据');
  if (row.has_description) labels.push('描述');
  return labels.length ? labels.map(x => `<span>${x}</span>`).join('') : '—';
}
function updateBudget() {
  const demo=state.scope==='demo';
  const single=demo || (state.mode==='replay' && state.singleReplay);
  $('jobLabel').hidden=$('jobs').disabled=Boolean(single);
  $('pinBlock').hidden=$('pinCores').disabled=Boolean(single) || !state.config?.can_pin_cores;
  const pinned=!$('pinCores').disabled && $('pinCores').checked;
  const requested=single?1:Number($('jobs').value);
  const jobs=Math.min(requested,state.selected.size || requested);
  const workers=Number($('workers').value);
  const cpus=state.config?.logical_cpus;
  const hint=$('jobHint');
  const total=workers*jobs;
  if (!$('workers').validity.valid || !$('jobs').validity.valid) {
    hint.textContent='每例至少 1 线程，可同时运行 1 至 32 例。';
    hint.classList.add('warning');
    return;
  }
  const overloaded=cpus>0 && total>cpus;
  hint.classList.toggle('warning',overloaded);
  hint.textContent=`最多 ${jobs} 例 × ${fmt(workers)} 线程 = ${fmt(total)} 线程` +
    (cpus>0?` · 可用 ${fmt(cpus)} 个逻辑 CPU`:'') +
    (overloaded?'。线程数超出可用 CPU，建议降低并行数或每例线程数。':
     pinned?'。使用同类物理核，仍共享内存和带宽。':
     jobs>1?'。并行时会共享 CPU 和内存，正式计时建议串行。':'');
}
function updateReuseHint() {
  const groups=state.mode==='baseline' || $('linear').checked?'A / B':'A';
  const selected=$('reuseFrom').value;
  $('reuseLabel').textContent=`复用历史基线（${groups}）`;
  $('reuseState').textContent=selected?`已选历史 ${groups}`:'';
  $('reuseHint').textContent=selected ?
    '逐例逐组核对输入和求解设置。匹配时沿用原耗时，缺失或不兼容时重新求解。正式计时建议关闭。' :
    '可选已结束的记录，包括中断前的结果。与 C 组模型选择相互独立。';
}
function resetReuse() {
  $('reuseFrom').value='';
  updateReuseHint();
}
for (const id of ['jobs','workers']) $(id).oninput=updateBudget;
$('pinCores').onchange=updateBudget;
$('relativeGap').oninput=()=>{
  const percent=Number($('relativeGap').value);
  $('relativeGap').setCustomValidity(percent>=100?'相对 gap 必须小于 100%。':'');
  $('gapHint').classList.toggle('warning',percent>0);
};
$('reuseFrom').onchange=updateReuseHint;
function counts() {
  const size = state.selected.size;
  updateBudget();
  const visible = new Set(filtered().map(row=>row.instance));
  const hidden = [...state.selected].filter(name=>!visible.has(name)).length;
  $('selected').textContent = `已选 ${size} 个算例` + (hidden ? `（筛选外 ${hidden}）` : '');
  $('clearSelection').disabled = !size;
  $('start').disabled = !size || state.pending || Boolean(state.active);
  $('groups').textContent = state.active ? '已有实验运行中' :
    state.mode === 'baseline' ? 'A + B' : $('linear').checked ? 'A + C + B' : 'A + C';
}
function showRows() {
  const rows = filtered();
  const pages = Math.max(1, Math.ceil(rows.length / pageSize));
  state.page = Math.max(0, Math.min(pages-1,state.page));
  const current = rows.slice(state.page*pageSize, (state.page+1)*pageSize);
  const enabled = current.filter(selectable);
  const selected = enabled.filter(row => state.selected.has(row.instance));
  $('count').textContent = `${state.rows.length} 个${state.scope==='toy'?'合成算例':'纯整数实例'}`;
  $('matches').textContent = `匹配 ${rows.length} 个 · 可选 ${rows.filter(selectable).length} 个`;
  $('catalogBody').innerHTML = current.map(row => {
    const chosen = state.selected.has(row.instance);
    const name = escapeHTML(row.instance);
    const warning = !row.available ? '缺少或存在多个 MPS' : !selectable(row) ? '无可复用候选' : '';
    return `<tr class="${chosen?'chosen':''}">
      <td><input type="checkbox" value="${name}" aria-label="选择 ${name}" ${chosen?'checked':''} ${selectable(row)?'':'disabled'}></td>
      <td><button class="case-name" data-name="${name}">${name}</button>
        ${warning?`<span class="missing">${warning}</span>`:''}</td>
      <td><span class="tier ${row.tier}" title="${escapeHTML(row.subtier_reason)}">${row.subtier}</span></td>
      <td class="num">${fmt(row.binaries+row.integers)}</td><td class="num">${fmt(row.constraints)}</td>
      <td><div class="evidence">${sourceLabels(row)}</div></td></tr>`;
  }).join('') || `<tr><td class="empty" colspan="6">${escapeHTML(state.error || '没有符合条件的算例，请调整筛选条件。')}</td></tr>`;
  $('pageCheck').disabled = !enabled.length;
  $('pageCheck').checked = enabled.length > 0 && enabled.length === selected.length;
  $('pageCheck').indeterminate = selected.length > 0 && selected.length < enabled.length;
  $('prev').disabled = state.page === 0;
  $('next').disabled = state.page === pages - 1;
  $('pageNumber').textContent = `${state.page+1} / ${pages}`;
  $('allResults').disabled = !rows.some(selectable);
  $('filterName').textContent = state.filteredTiers.length ? `优先级 (${state.filteredTiers.length})` : '全部优先级';
  counts();
}
function setSelected(rows, selected) {
  for (const row of rows.filter(selectable)) {
    if (selected) state.selected.add(row.instance);
    else state.selected.delete(row.instance);
  }
  showRows();
}
async function loadCatalog() {
  const version = ++state.generation;
  const demo = state.scope === 'demo';
  $('demoHelp').hidden = !demo;
  $('filter').disabled = demo;
  if (demo) {
    state.filteredTiers = [];
    $('search').value = '';
  } else if (state.savedBudget) {
    for (const [id,value] of Object.entries(state.savedBudget)) $(id).value=value;
    $('relativeGap').oninput();
    state.savedBudget=null;
  }
  state.rows = [];
  state.page = 0;
  state.selected.clear();
  state.error = '正在读取本地索引…';
  showRows();
  const params = new URLSearchParams({scope:state.scope,index:state.paths.index,instances:state.paths.instances});
  try {
    const result = await api('catalog?' + params);
    if (version !== state.generation) return;
    state.rows = result.rows;
    state.tiers = result.tiers;
    if (demo && state.mode !== 'replay') state.selected.add('choice');
    if (result.warning) showError(result.warning);
    state.error = '';
  } catch (error) {
    if (version !== state.generation) return;
    state.error = error.message + '。请打开「数据路径」检查文件位置。';
  }
  showRows();
}
function openFilter() {
  const markup = [];
  for (const tier of ['P1','P2','P3','P4']) {
    const labels = Object.keys(state.tiers).filter(key => key.startsWith(tier));
    if (!labels.length) continue;
    const rows = state.rows.filter(row => row.tier === tier);
    const sub = labels.length > 1;
    markup.push(`<label class="parent"><input type="checkbox" ${sub?'data-parent':'data-sub'}="${tier}">${tier} ${sub?'全部':escapeHTML(state.tiers[tier])}<small>${rows.length}</small></label>`);
    if (sub) for (const key of labels) {
      markup.push(`<label class="child"><input type="checkbox" data-sub="${key}">${key} · ${escapeHTML(state.tiers[key])}<small>${rows.filter(r=>r.subtier===key).length}</small></label>`);
    }
  }
  $('tierOptions').innerHTML = markup.join('');
  for (const box of $('tierOptions').querySelectorAll('[data-sub]')) {
    box.checked = state.filteredTiers.includes(box.dataset.sub);
  }
  updateParents();
  $('tiersDialog').showModal();
}
function updateParents() {
  for (const parent of $('tierOptions').querySelectorAll('[data-parent]')) {
    const children = [...$('tierOptions').querySelectorAll(`[data-sub^="${parent.dataset.parent}"]`)];
    parent.checked = children.every(box => box.checked);
    parent.indeterminate = !parent.checked && children.some(box => box.checked);
  }
}
$('tierOptions').onchange = event => {
  const tier = event.target.dataset.parent;
  if (tier) for (const box of $('tierOptions').querySelectorAll(`[data-sub^="${tier}"]`)) box.checked = event.target.checked;
  updateParents();
};
$('filter').onclick = openFilter;
$('resetTiers').onclick = () => {
  for (const box of $('tierOptions').querySelectorAll('input')) box.checked = false;
  updateParents();
};
$('applyTiers').onclick = () => {
  state.filteredTiers = [...$('tierOptions').querySelectorAll('[data-sub]:checked')].map(box => box.dataset.sub);
  $('tiersDialog').close();
  state.page=0;
  showRows();
};
$('scope').onclick = event => {
  const scope = event.target.dataset.value;
  if (!scope || state.scope === scope) return;
  state.scope = scope;
  switchControl('scope', scope);
  loadCatalog();
};
$('demoDefaults').onclick = () => {
  state.savedBudget ??= Object.fromEntries(['seconds','workers','audit','checkpoints','relativeGap'].map(k=>[k,$(k).value]));
  $('seconds').value = '30';
  $('workers').value = '1';
  $('audit').value = '8';
  $('checkpoints').value = '';
  $('relativeGap').value = '0';
  $('relativeGap').oninput();
  setSelected(state.rows, true);
};
$('search').oninput = () => { state.page = 0; showRows(); };
$('prev').onclick = () => { state.page--; showRows(); };
$('next').onclick = () => { state.page++; showRows(); };
$('allResults').onclick = () => setSelected(filtered(), true);
$('pageCheck').onchange = event => setSelected(filtered().slice(state.page*pageSize,(state.page+1)*pageSize),event.target.checked);
$('clearSelection').onclick = () => { state.selected.clear(); showRows(); };
$('catalogBody').onchange = event => {
  const box = event.target;
  if (box.checked) state.selected.add(box.value);
  else state.selected.delete(box.value);
  showRows();
};
$('catalogBody').onclick = event => {
  const row = state.rows.find(r=>r.instance===event.target.dataset.name);
  if (!row) return;
  $('infoBody').innerHTML = `<h2>${escapeHTML(row.instance)}</h2>
    <p>${row.subtier} · ${escapeHTML(row.subtier_reason)}</p>
    <div class="stats block">${metric('二元变量',fmt(row.binaries))}${metric('一般整数',fmt(row.integers))}${metric('约束',fmt(row.constraints))}</div>
    <h3 class="block">索引资料</h3><p>${escapeHTML(row.description || '无问题描述')}</p>
    <pre>${escapeHTML([row.source_location,row.data_note].filter(Boolean).join('\n') || '仅原始矩阵')}</pre>`;
  $('info').showModal();
};
$('pathsButton').onclick = () => {
  for (const key of paths) $(key).value = state.paths[key] || '';
  $('paths').showModal();
};
$('pathForm').onsubmit = event => {
  event.preventDefault();
  for (const key of paths) state.paths[key] = $(key).value.trim();
  $('paths').close();
  if (state.scope==='demo' || state.scope==='toy') {
    state.scope='benchmark';
    switchControl('scope', state.scope);
  }
  loadCatalog();
};
for (const button of document.querySelectorAll('[data-close]')) {
  button.onclick = () => button.closest('dialog').close();
}


function asCases(report) {
  if (!report) return [];
  if (Array.isArray(report.cases)) return report.cases;
  return [{...report, ...report.groups}];
}
function canReplay(row) {
  return row.C && (row.C.kind || row.C.directory);
}
const runPath = id => 'runs/' + encodeURIComponent(id);
async function changeReplay() {
  const id = $('replay').value;
  state.singleReplay=false;
  state.selected.clear();
  counts();
  state.replayNames = new Set();
  $('replayHint').textContent = '请选择含 C 组模型的历史实验。';
  if (id) {
    const {report} = await api(runPath(id)+'?view=summary');
    if (state.mode !== 'replay' || $('replay').value !== id) return;
    state.singleReplay=Boolean(report && !Array.isArray(report.cases));
    state.replayNames = new Set(asCases(report).filter(canReplay).map(r=>r.instance));
    $('replayHint').textContent = `本次记录含 ${state.replayNames.size} 个可复用候选，已勾选当前集合内可用的算例。`;
  }
  state.selected = new Set(state.rows.filter(selectable).map(r=>r.instance));
  showRows();
}
function updateMode() {
  const live = state.mode === 'live';
  const baseline = state.mode === 'baseline';
  $('connection').hidden = $('liveFields').hidden = !live;
  for (const input of document.querySelectorAll('#connection input,#liveFields input')) input.disabled = !live;
  $('replayBlock').hidden = state.mode !== 'replay';
  $('linearBlock').hidden = $('auditLabel').hidden = baseline;
  $('audit').disabled = baseline;
  $('pair').textContent = baseline ? '基线对照' : '主要对照';
  $('pairTag').textContent = baseline ? 'A / B' : 'A / C';
  $('rightKey').className = baseline ? 'b' : 'c';
  $('rightKey').textContent = baseline ? 'B' : 'C';
  $('rightLabel').textContent = baseline ? '逐行线性翻译' : live ? 'LLM 重构模型' : '冻结的重构模型';
  const needsFzn = live && ['fzn','both'].includes($('context').value);
  if (needsFzn) $('linear').checked = true;
  if (needsFzn) $('backend').value='minizinc';
  $('linear').disabled = needsFzn;
  $('backendBlock').hidden = !baseline && !$('linear').checked;
  $('backend').disabled = needsFzn || $('backendBlock').hidden;
  const native = $('backend').value==='ortools' && !$('backend').disabled;
  $('cpSearch').disabled=baseline && native;
  if (baseline && native) $('rightLabel').textContent='OR-Tools 原生导入 MPS';
  $('backendHint').textContent=needsFzn ? '提供 FZN 摘录时使用 MiniZinc。' :
    native ? 'B 由 OR-Tools 自动缩放，结果按原 MPS 回验。C 仍用精确整数化。' :
    state.config?.native_sat ? '' : '原生入口需要 Python 版 OR-Tools。Mac 可用 bash scripts/mac.sh native 启动。';
  const allowSummary = $('wire').value==='responses' && $('effort').value!=='none';
  $('askSummary').disabled=!live || !allowSummary;
  $('reasonHint').textContent=allowSummary ? '仅记录接口公开的摘要。可用性取决于模型和推理强度。' :
    '请求摘要需使用支持推理的 Responses 模型。';
  $('formError').textContent = '';
  updateConnectionState();
  $('endpointHint').textContent = '接口地址末尾会自动追加 ' +
    ($('wire').value==='responses' ? '/responses' : '/chat/completions');
  const base = $('baseUrl').value.trim().replace(/\/+$/, '');
  const official = base===state.config?.openai?.base_url;
  $('externalNotice').hidden = !official;
  const saved = official ? state.config.openai.has_api_key : base && base===state.config?.base_url && state.config.has_api_key;
  $('keyLabel').textContent = official && !saved ? 'OpenAI API Key（必填）' : 'API Key（可选）';
  $('key').required = Boolean(official && !saved && live);
  $('key').placeholder = saved ? '已配置对应接口密钥' : '用于测试和本次实验';
  updateReuseHint();
  counts();
}

// Share only the model connection fields. A test never needs experiment data.
function connectionParams() {
  return {
    base_url:$('baseUrl').value.trim(), llm_model:$('model').value.trim(),
    llm_timeout:Number($('llmTimeout').value), api_key:$('key').value, wire_api:$('wire').value,
    reasoning_effort:$('effort').value, reasoning_summary:!$('askSummary').disabled && $('askSummary').checked
  };
}
let diagnosisVersion=0;
function updateConnectionState() {
  const labels={ok:'测试通过',warning:'需检查',error:'测试失败'};
  const filled=$('baseUrl').value.trim() && $('model').value.trim();
  $('connectionState').textContent=labels[$('connectionResult').dataset.status] || (filled?'已填写':'待设置');
}
function clearDiagnosis() {
  ++diagnosisVersion;
  $('connectionResult').hidden=true;
  delete $('connectionResult').dataset.status;
  $('diagnosisDetails').open=false;
  $('manualDiagnosis').hidden=true;
  $('manualDiagnosis').value='';
  $('copyStatus').textContent='';
  $('testConnection').disabled=false;
  $('testConnection').textContent='测试连接';
  updateConnectionState();
}
function showDiagnosis({status,title,hint,details=[],report=''}) {
  const fields=$('diagnosisFields');
  fields.replaceChildren();
  for (const {label,value} of details) {
    const term=document.createElement('dt'), description=document.createElement('dd');
    term.textContent=label;
    description.textContent=value;
    fields.append(term,description);
  }
  $('diagnosisTitle').textContent=title;
  $('diagnosisHint').textContent=hint;
  $('diagnosisDetails').hidden=!fields.childElementCount;
  $('copyDiagnosis').hidden=!report;
  $('manualDiagnosis').value=report;
  $('connectionResult').dataset.status=status;
  $('connectionResult').hidden=false;
  updateConnectionState();
}
for (const key of ['baseUrl','model','wire','key','llmTimeout','effort','askSummary']) {
  $(key).addEventListener('input',clearDiagnosis);
}
$('testConnection').onclick=async()=>{
  const button=$('testConnection');
  if (button.disabled || state.mode!=='live') return;
  clearDiagnosis();
  const version=diagnosisVersion;
  button.disabled=true;
  button.textContent='测试中…';
  $('connectionState').textContent='测试中…';
  try {
    const result=await api('connection-test',connectionParams());
    if (version===diagnosisVersion) showDiagnosis(result);
  } catch (error) {
    if (version===diagnosisVersion) showDiagnosis({
      status:'error', title:'无法获取测试结果', hint:error.message || '请检查本机实验台服务是否仍在运行。'
    });
  } finally {
    if (version===diagnosisVersion) {
      button.disabled=false;
      button.textContent='测试连接';
    }
  }
};
$('copyDiagnosis').onclick=async()=>{
  const text=$('manualDiagnosis');
  const version=diagnosisVersion;
  try {
    await navigator.clipboard.writeText(text.value);
    if (version===diagnosisVersion) {
      text.hidden=true;
      $('copyStatus').textContent='已复制，请核对后分享。';
    }
  } catch {
    if (version!==diagnosisVersion) return;
    $('copyStatus').textContent='请手动复制下方文本。';
    text.hidden=false;
    text.focus();
    text.select();
  }
};
async function chooseMode(mode, replayId) {
  if (mode!==state.mode) clearDiagnosis();
  state.mode = mode;
  if (mode==='replay') state.selected.clear();
  switchControl('mode',mode);
  updateMode();
  if (mode === 'replay') {
    await loadRuns();
    const choices = state.runs.filter(r=>r.completed);
    $('replay').innerHTML = choices.map(r=>`<option value="${escapeHTML(r.id)}">${escapeHTML(r.id)}</option>`).join('');
    if (replayId) $('replay').value = replayId;
    await changeReplay();
  } else {
    state.replayNames = null;
    showRows();
  }
}
$('mode').onclick = event => {
  if (event.target.dataset.value) chooseMode(event.target.dataset.value).catch(showError);
};
$('replay').onchange = () => changeReplay().catch(showError);
for (const key of ['linear','context','baseUrl','model','backend','effort','wire']) $(key).oninput = updateMode;
$('baseUrl').addEventListener('input', () => { $('key').value=''; });
$('openai').onclick = () => {
  const preset=state.config.openai;
  if ($('baseUrl').value.trim() !== preset.base_url) $('key').value='';
  $('baseUrl').value=preset.base_url;
  $('model').value=preset.model;
  $('wire').value=preset.wire_api;
  clearDiagnosis();
  updateMode();
  if (!preset.has_api_key) $('key').focus();
};
$('settings').addEventListener('invalid', event => {
  const panel = event.target.closest('details');
  if (panel) panel.open = true;
},true);
$('settings').onsubmit = async event => {
  event.preventDefault();
  if (state.pending || !state.selected.size) return;
  const live = state.mode==='live';
  if (live && (!$('model').value.trim() || !$('baseUrl').value.trim())) {
    $('connection').open = true;
    $('formError').textContent = '请先在「模型连接」中填写接口地址和模型名称。';
    (!$('baseUrl').value.trim() ? $('baseUrl') : $('model')).focus();
    return;
  }
  const checkpoints = $('checkpoints').value.trim().split(/[\s,，]+/).filter(Boolean).map(Number);
  if (checkpoints.some(s=>!Number.isFinite(s) || s<=0 || s>Number($('seconds').value))) {
    $('advanced').open = true;
    $('formError').textContent = '统计时间点应在 0 和每组时限之间。';
    $('checkpoints').focus();
    return;
  }
  state.pending=true;
  counts();
  $('formError').textContent = '';
  const params = {
    ...state.paths, mode:state.mode, scope:state.scope, names:[...state.selected], checkpoints,
    seconds:Number($('seconds').value), workers:Number($('workers').value), seed:Number($('seed').value),
    relative_gap:Number($('relativeGap').value)/100, detailed_logs:$('detailedLogs').checked,
    pin_cores:!$('pinCores').disabled && $('pinCores').checked,
    cp_search:$('cpSearch').value, skip_linear:state.mode!=='baseline' && !$('linear').checked,
    linear_backend:$('backend').disabled?'minizinc':$('backend').value,
    audit_limit:state.mode==='baseline'?0:Number($('audit').value)
  };
  if (state.scope!=='demo') params.jobs=state.selected.size>1?Number($('jobs').value):1;
  if ($('reuseFrom').value) params.reuse_from=$('reuseFrom').value;
  if (live) Object.assign(params,connectionParams(),{
    matrix_context:$('context').value, repairs:Number($('repairs').value), llm_retries:Number($('llmRetries').value)
  });
  if (state.mode==='replay') params.replay_from=$('replay').value;
  try {
    const result = await api('runs',params);
    resetReuse();
    if ($('key').value) clearDiagnosis();
    $('key').value='';
    state.runId=result.id;
    await showHistory();
  } catch(error) {
    $('formError').textContent = error.message;
  } finally {
    state.pending=false;
    counts();
  }
};
const statusText = {running:'运行中',completed:'已结束',failed:'需检查',stopped:'已停止'};
const resultText = {
  OPTIMAL:'最优',FEASIBLE:'可行',UNKNOWN:'限时未解',INFEASIBLE:'不可行',ERROR:'执行错误',
  VALIDATION_FAILED:'验证失败',UNSUPPORTED:'暂不支持',MISSING_INPUT:'缺少输入',PARTIAL:'部分完成',
  COMPLETED:'已完成',UNAVAILABLE:'不可用',UNBOUNDED:'无界'
};
const comparisonText = {
  C_faster:'C 更快',A_faster:'A 更快',C_only_optimal:'仅 C 证优',A_only_optimal:'仅 A 证优',
  tie:'用时相同',neither_optimal:'均未证优',excluded:'排除',unavailable:'无配对'
};
const statusBadge = status => `<span class="badge ${Object.hasOwn(statusText,status)?status:'stopped'}">${escapeHTML(statusText[status] || status)}</span>`;
const metric = (name,value) => `<div><span>${escapeHTML(name)}</span><strong>${escapeHTML(value)}</strong></div>`;
const label = status => escapeHTML(resultText[status] || status || '—');
const solverLabel = g => g.gap_termination ? '可行（容差模式）' : label(g.status);
function solverSetup(settings={}) {
  const parts=[];
  if (settings.relative_gap_limit!=null) {
    parts.push('相对 gap ' + Number((100*settings.relative_gap_limit).toPrecision(10)) + '%');
  }
  if (settings.pin_cores) {
    const cpus=settings.assigned_cpus;
    parts.push(Array.isArray(cpus)?'绑定 CPU '+cpus.map(Number).join(', '):'按物理核绑定');
  }
  if (settings.detailed_logs) parts.push('详细求解日志');
  return parts;
}
function toleranceNote(settings) {
  return settings?.relative_gap_limit>0 ?
    '<div class="history-note">本次启用相对 gap。求解器按容差报告的最优状态仅记为可行，不计入严格证优配对。目标接近零时，两端的相对 gap 定义可能不同。</div>' : '';
}
function renderHistory() {
  $('runList').innerHTML = state.runs.map(run=>`<button data-run="${escapeHTML(run.id)}" class="${state.runId===run.id?'on':''}">
    <span class="run-id">${escapeHTML(run.id)}</span>
    <span class="row apart">${statusBadge(run.status)}<small>${run.completed} / ${run.total} 例</small></span></button>`).join('') ||
    '<div class="empty">还没有实验记录</div>';
}
async function loadRuns() {
  const {runs, active} = await api('runs');
  state.runs = runs;
  state.active = active;
  const selector=$('reuseFrom');
  const selected=selector.value;
  const choices=runs.filter(r=>r.status!=='running' && (r.supports_reuse ?? (r.completed>0)));
  selector.replaceChildren(new Option('不复用，重新求解',''),...choices.map(r=>
    new Option(`${r.id} · ${r.completed?r.completed+' 例':'基线快照'} · ${statusText[r.status] || r.status}`,r.id)));
  if (choices.some(r=>r.id===selected)) selector.value=selected;
  updateReuseHint();
  $('service').textContent = active ? '实验运行中' : '本地服务';
  counts();
}
function table(headers, rows) {
  return `<div class="scroll"><table><thead><tr>${headers.map(h=>`<th>${escapeHTML(h)}</th>`).join('')}</tr></thead>
    <tbody>${rows.map(row=>`<tr>${row.map(cell=>`<td>${cell}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}
// Keep exact fractions in JSON. Use decimal long division (no binary float or lost integer digits).
function objectiveCell(value) {
  if (value==null) return '—';
  const raw=String(value);
  const match=/^(-?)(\d+)\/(\d+)$/.exec(raw);
  if (!match || raw.length>600) return escapeHTML(raw);
  const n=BigInt(match[2]), d=BigInt(match[3]);
  if (!d) return '—';
  let remainder=n%d, tail='';
  while (remainder && tail.length<12) {
    remainder*=10n;
    tail+=String(remainder/d);
    remainder%=d;
  }
  // Tiny or repeating values must not be mistaken for exact zero or a rounded bound.
  if (remainder) {
    const approx=Number(n)/Number(d);
    if (!Number.isFinite(approx) || approx===0) return escapeHTML(raw);
    return `<span title="${raw}">≈${match[1]}${Number(approx.toPrecision(12))}</span>`;
  }
  return `<span title="${raw}">${match[1]}${n/d}${tail?'.'+tail:''}</span>`;
}
function historyBadge(group) {
  const source=group?.reused_from;
  if (!source) return '';
  const hint=`沿用历史耗时 · ${source.run_id || '历史记录'} · 并行上限 ${fmt(source.jobs || 1)} 例`;
  return ` <span class="history-badge${source.different_jobs?' mismatch':''}" title="${escapeHTML(hint)}">${source.different_jobs?'历史 · 并行数不同':'历史'}</span>`;
}
function reuseNotes(report) {
  const reuse=report.baseline_reuse;
  const lines=[];
  let reused=false;
  for (const key of ['A','B']) {
    const source=report.groups?.[key]?.reused_from;
    if (source) {
      reused=true;
      const via=source.via && source.via!==source.run_id ? `，经 ${source.via} 复用`:'';
      lines.push(`${key} 沿用 ${source.run_id || reuse?.run_id} 的结果和耗时（并行上限 ${fmt(source.jobs || 1)} 例${via}）${source.different_jobs?'，与本次并行数不同。':''}`);
    } else if (reuse?.misses?.[key]) lines.push(`${key} 重新求解 · ${reuse.misses[key]}`);
  }
  if (reused) lines.push('历史记录与本次负载可能不同，比较时请核对运行环境。');
  return lines.length?`<div class="history-note">${lines.map(escapeHTML).join('<br>')}</div>`:'';
}
function groupDetail(report) {
  const groups = report.groups || {};
  const keys = ['A','C','B'].filter(k=>groups[k]);
  const primary = report.primary_comparison || {};
  const metrics = keys.map(k=>{
    const group = groups[k];
    const verification = group.verification === 'PASS' ? '通过' : group.verification === 'FAIL' ? '失败' : '无解可验';
    return [k+historyBadge(group),solverLabel(group),objectiveCell(group.original_objective),objectiveCell(group.original_bound),
            seconds(group.first_solution_seconds),seconds(group.seconds),verification];
  });
  const points = [...new Set(keys.flatMap(k=>(groups[k].performance?.checkpoints||[]).map(p=>p.seconds)))].sort((a,b)=>a-b);
  const snapshots = points.map(t=>[`${t} s`, ...keys.map(k=>{
    const point=groups[k].performance?.checkpoints?.find(p=>p.seconds===t);
    if (!point) return '—';
    const value = objectiveCell(point.original_objective);
    const mark = point.incumbent_status==='solver_reported'?' *':'';
    return `${value}${mark} / ${objectiveCell(point.original_bound)}`;
  })]);
  const attempts = (report.attempts || []).map((trial,i)=>{
    const description = [trial.mapping,trial.justification].filter(Boolean).join('\n\n');
    const error = trial.failure_reason || trial.verification_error || trial.contradiction || (trial.status==='ERROR' && trial.diagnostic);
    return `<details><summary>第 ${i+1} 轮 · ${solverLabel(trial)} ${trial.repair_requested?' · 已反馈修复':''}</summary>
      ${error?`<p class="error">${escapeHTML(error)}</p>`:''}
      <p>${escapeHTML(trial.kind)} · 生成 ${seconds(trial.generation_seconds)} · 求解 ${seconds(trial.seconds)}</p>
      ${trial.model_changed===false?'<p>此轮模型与线性基线的文本相同。</p>':''}
      ${description?`<pre>${escapeHTML(description)}</pre>`:''}
      ${trial.mapping_file?`<p>映射文件 ${escapeHTML(trial.directory)}/mapping.json</p>`:''}</details>`;
  }).join('');
  const comparison = groups.A && groups.B && !groups.C ? 'A / B 基线对照' : comparisonText[primary.outcome] || '单例结果';
  const errors=keys.map(k=>{
    const g=groups[k];
    const msg=g.verification_error || g.contradiction || (g.audit?.status==='FAIL' && g.audit.diagnostic) ||
        (['ERROR','UNAVAILABLE'].includes(g.status) && g.diagnostic);
    const originalUnits=k==='A' || (k==='B' && g.numeric_mode==='ortools_mip_scaling');
    const reported=originalUnits && g.objective!=null && g.verification==='FAIL' ?
        `求解器报告目标 ${objectiveCell(g.objective)}，原解回验失败。 `:'';
    return msg?`<p class="error">${k} · ${reported}${escapeHTML(msg)}</p>`:'';
  }).join('');
  return `<h2>${escapeHTML(report.instance)}</h2>
    <p>${label(report.status)} · ${escapeHTML(comparison)} · ${fmt(report.limit_seconds)} s / 组${report.workers!=null?` · 每例 ${fmt(report.workers)} 线程`:''}${report.protocol?.jobs>1?` · 并行上限 ${fmt(report.protocol.jobs)} 例`:''}</p>
    ${report.protocol?`<p>${escapeHTML(solverSetup(report.protocol).join(' · '))}</p>`:''}
    ${toleranceNote(report.protocol)}
    ${reuseNotes(report)}
    ${report.diagnostic?`<p class="error">${escapeHTML(report.diagnostic)}</p>`:''}
    <div class="block">${table(['组','求解状态','目标值','界','首解','墙钟','原解回验'],metrics)}</div>
    ${errors}
    ${groups.B?.numeric_mode==='ortools_mip_scaling'?'<p>B 由 OR-Tools 直接读取 MPS 并自动缩放。该入口不提供首解时间，最优状态受数值容差影响。</p>':''}
    ${points.length?`<details class="block"><summary>分时目标值 / 界 <small>${points.length} 个时间点</small></summary>${table(['时间',...keys],snapshots)}<p>* 为求解器报告的中间解。数值使用原模型单位，悬停在小数上可查看原分数。</p></details>`:''}
    ${groups.C?`<div class="stats block">${metric('A / C 求解用时比',primary.A_over_C_wall_time!=null ? primary.A_over_C_wall_time.toFixed(2)+'×':'—')}
      ${metric('A 求解墙钟',seconds(groups.A?.seconds))}${metric('C 最后一轮求解墙钟',seconds(groups.C.seconds))}</div>
      <p>用时比大于 1 表示 C 求解更快。求解墙钟不含模型请求与重试等待。C 的最优证明针对候选模型，回验只检查返回的赋值。</p>
      <details><summary>生成与路线耗时</summary>
        ${table(['生成总耗时','C 路线耗时','A / C 路线用时比'],[[seconds(report.candidate_generation_seconds),seconds(primary.candidate_route_seconds),primary.A_over_C_route_time!=null ? primary.A_over_C_route_time.toFixed(2)+'×':'—']])}
        <p>生成耗时包含网络请求和重试等待，路线耗时还计入转换与各轮求解。</p></details>`:''}
    ${report.replay?.generation_seconds!=null?`<p>冻结候选最初生成用时 ${seconds(report.replay.generation_seconds)}，本次单列。</p>`:''}
    ${keys.length?solverPanel(state.runId,report.instance):''}
    ${tracePanel(report,state.runId)}
    ${attempts?`<details><summary>候选与修复 <small>${report.attempts.length} 轮</small></summary>${attempts}</details>`:''}
    <details><summary>求解参数与输入资料</summary><pre>${escapeHTML(JSON.stringify({protocol:report.protocol,evidence:report.evidence,
      solvers:keys.map(key=>({group:key,options:groups[key].applied_options,version:groups[key].version||groups[key].solver_version}))},null,2))}</pre></details>`;
}
function batchGroupLabel(key, rows) {
  if (key==='B' && rows.some(row=>row.B?.numeric_mode==='ortools_mip_scaling')) return 'B · 原生 SAT';
  return {A:'A · HiGHS',C:'C · 重构 CP',B:'B · 线性 CP'}[key];
}
function drawAggregate(report, rows) {
  const outcomes = report.primary_comparison?.outcome_counts || {};
  const paired = report.primary_comparison?.matched_optimal_pairs;
  const showAC = rows.some(row=>row.A) && rows.some(row=>row.C);
  const keys = ['A','C','B'].filter(k=>rows.some(row=>row[k]));
  const history=['A','B'].filter(k=>keys.includes(k)).map(k=>[k,rows.filter(row=>row[k]?.reused_from).length]);
  const reused=history.some(([,count])=>count);
  const mismatches=rows.filter(row=>['A','B'].some(k=>row[k]?.reused_from?.different_jobs)).length;
  const parallel=(report.effective_jobs ?? report.jobs)>1;
  const setup=[];
  if (report.jobs!=null) setup.push(`并行上限 ${fmt(report.effective_jobs ?? report.jobs)} 例`);
  if (report.workers!=null) setup.push(`每例 ${fmt(report.workers)} 线程`);
  setup.push(...solverSetup(report));
  if (report.reuse_from || reused) setup.push('复用基线 ' + (history.map(([k,count])=>`${k} ${count} 例`).join('、') || '0 例') +
    (report.reuse_from?`（来源 ${report.reuse_from}）`:''));
  const cuts = report.performance?.checkpoints || [];
  const main = report.primary_comparison;
  const percent = value => value == null ? '—' : (100*value).toFixed(1) + '%';
  const rates = [['最后一轮求解', outcomes.C_faster || 0, percent(main?.C_faster_fraction_of_selected), percent(main?.C_faster_fraction_of_matched)]];
  if (main?.route_matched_pairs!=null) {
    rates.push(['含转换、生成和各轮求解', Number(main.C_route_faster), percent(main.C_route_faster_fraction_of_selected),
      percent(main.C_route_faster_fraction_of_matched)]);
  }
  const proportions = showAC && paired!=null && !report.relative_gap_limit ? `
    ${table(['计时范围','C 更快例数','占已统计算例','占可比配对'],rates)}
    <p>仅比较双方证优、回验通过且目标一致的算例。以最后一轮求解为主，路线用时包含模型请求和重试等待。缺少路线用时的配对不参与第二行比较。</p>
    ${rows.some(row=>row.candidate_source==='frozen_run')?'<p>复用模型时，生成用时计为零。</p>':''}
    ${main.C_unchanged_models?`<p>有 ${Number(main.C_unchanged_models)} 例 C 模型与线性基线的文本相同。</p>`:''}` : '';
  const reviewCount = rows.filter(needsReview).length;
  const infCounts = keys.map(k=>[k,rows.filter(row=>row[k]?.status==='INFEASIBLE').length]);
  const infNote = infCounts.some(([,n])=>n) ?
    '<p>求解器报告不可行 · '+infCounts.map(([k,n])=>k+' '+n+' 例').join('，')+'。单列统计，不计入同值证优配对。</p>' : '';
  const metrics = report.relative_gap_limit>0 ?
    keys.map(k=>metric(k+' · 容差返回且回验通过',rows.filter(row=>row[k]?.gap_termination && row[k]?.verification==='PASS').length)).join('') :
    showAC && paired!=null ?
    `${metric('同值证优配对',paired)}${metric('C 求解更快',outcomes.C_faster||0)}${metric('仅 C 证优',outcomes.C_only_optimal||0)}${metric('仅 A 证优',outcomes.A_only_optimal||0)}` :
    keys.map(k=>metric(`${k} · 最终回验通过`,rows.filter(row=>row[k]?.verification==='PASS').length)).join('');
  const tiers=[...new Set(rows.map(row=>row.subtier||row.tier).filter(Boolean))].sort();
  const filters = showAC ? ['C_faster','A_faster','tie','C_only_optimal','A_only_optimal','neither_optimal','excluded','unavailable'] : [];
  return `${setup.length?`<p class="batch-setup">${escapeHTML(setup.join(' · '))}</p>`:''}
    ${toleranceNote(report)}
    ${parallel || reused?`<div class="history-note">${mismatches?`<strong>有 ${mismatches} 例复用了不同并行数下的结果。</strong>`:''}${reused?'标记为「历史」的组沿用原始耗时。':''}${parallel?(report.pin_cores?'绑定物理核后仍共享内存和带宽。':'并行运行会共享 CPU 和内存。'):''}运行负载可能不同，正式计时建议关闭复用并串行复测。</div>`:''}
    <div class="stats block">${metrics}${metric('需检查',reviewCount)}</div>
    ${infNote}
    ${analysisPanel(state.runId,rows)}
    ${proportions || cuts.length ? `<details id="compareDetails"><summary>${proportions?'A / C 用时对照与分时统计':'分时统计'}</summary>
      ${proportions}
      ${cuts.length?`<div class="row apart block"><h3>预算内表现</h3><select id="cut" aria-label="选择统计时间点">
        ${cuts.map((c,i)=>`<option value="${i}" ${i===cuts.length-1?'selected':''}>${Number(c.seconds)} 秒</option>`).join('')}</select></div>
        <div id="budget"></div>`:''}
    </details>`:''}
    <div class="row apart block"><h3>算例结果</h3>
      ${showAC && keys.includes('B')?'<label><input type="checkbox" id="includeB"> 显示 B 组</label>':''}
    </div>
    <div id="batchTools" class="row">
      <input id="batchSearch" type="search" placeholder="搜索算例名" aria-label="搜索结果中的算例名">
      <select id="batchOutcome" aria-label="筛选对照结果"><option value="">全部结果</option>
        <option value="review">需检查 (${reviewCount})</option>
        ${filters.map(k=>`<option value="${k}">${comparisonText[k]} (${outcomes[k]||0})</option>`).join('')}</select>
      <select id="batchTier" aria-label="筛选优先级"><option value="">全部优先级</option>
        ${tiers.map(t=>`<option>${escapeHTML(t)}</option>`).join('')}</select>
      <select id="batchSort" aria-label="排序"><option value="">实验顺序</option>
        ${showAC?'<option value="speed">A/C 用时比 ↓</option><option value="route">含生成用时比 ↓</option>':''}
        ${keys.includes('C')?'<option value="generation">生成耗时 ↓</option>':''}
        <option value="name">名称升序</option></select>
    </div>
    <div id="batchTable"></div>
    <div class="row apart pages"><span id="batchCount" aria-live="polite"></span>
      <div class="row"><button id="batchPrev" class="outlined">上一页</button>
      <span id="batchPage"></span><button id="batchNext" class="outlined">下一页</button></div>
    </div>`;
}

function needsReview(row) {
  return row.status!=='COMPLETED' || row.primary_comparison?.outcome==='excluded' ||
    ['A','B','C'].some(k=>row[k]?.verification==='FAIL' || ['ERROR','UNAVAILABLE'].includes(row[k]?.status));
}

function initBatch(rows, saved) {
  const limit=10;
  let page=saved.page||0;
  const keys=['A','C','B'].filter(k=>rows.some(row=>row[k]));
  const compare=keys.includes('A') && keys.includes('C');
  function render() {
    const query=$('batchSearch').value.trim().toLowerCase(), tier=$('batchTier').value;
    const outcome=$('batchOutcome').value, sort=$('batchSort').value;
    const selected=rows.filter(row=>row.instance.toLowerCase().includes(query) &&
      (!tier || (row.subtier||row.tier)===tier) &&
      (!outcome || (outcome==='review'?needsReview(row):(row.primary_comparison?.outcome||'unavailable')===outcome)));
    const score=row=>sort==='generation'?row.candidate_generation_seconds:
      row.primary_comparison?.[sort==='route'?'A_over_C_route_time':'A_over_C_wall_time'];
    if (sort==='name') selected.sort((a,b)=>a.instance.localeCompare(b.instance));
    else if (sort) selected.sort((a,b)=>(score(b)??-1)-(score(a)??-1));
    const pages=Math.ceil(selected.length/limit);
    page=Math.max(0,Math.min(pages-1,page));
    $('batchPage').dataset.page=page;
    $('batchPage').textContent=pages?`${page+1} / ${pages}`:'—';
    $('batchPrev').disabled=!page;
    $('batchNext').disabled=page+1>=pages;
    $('batchCount').textContent=`筛选结果 ${selected.length} / ${rows.length} 例`;
    const shown=keys.filter(k=>k!=='B' || !$('includeB') || $('includeB').checked);
    const headers=['算例','优先级',...shown.map(k=>batchGroupLabel(k,rows)),
      compare?'对照结果':'状态'];
    const data=selected.slice(page*limit,(page+1)*limit).map(row=>{
      const outcome=row.primary_comparison?.outcome;
      const ratio=row.primary_comparison?.A_over_C_wall_time;
      const detail=compare && outcome && outcome!=='unavailable' ? comparisonText[outcome] : resultText[row.status];
      const color=needsReview(row)?'failed':outcome==='C_faster'?'c':outcome==='A_faster'?'a':'stopped';
      const extra=sort==='generation'?seconds(row.candidate_generation_seconds):
        sort==='route'?ratioText(row.primary_comparison?.A_over_C_route_time):ratioText(ratio);
      return [`<button class="case-name" data-case="${escapeHTML(row.instance)}">${escapeHTML(row.instance)}</button>`,
        escapeHTML(row.subtier||row.tier||'—'),...shown.map(k=>{
          const g=row[k];
          if (!g) return '—';
          const status=g.verification==='FAIL'?'<span class="error">回验失败</span>':solverLabel(g);
          const obj=g.original_objective==null?'':`<small>目标 ${objectiveCell(g.original_objective)}</small>`;
          return `${status} · ${seconds(g.seconds)}${historyBadge(g)}${obj}`;
        }),
        `<span class="badge ${color}">${escapeHTML(detail||row.status)}</span>${extra?`<small>${extra}</small>`:''}`];
    });
    if (sort==='generation') headers[headers.length-1]='对照 / 生成用时';
    if (sort==='route') headers[headers.length-1]='对照 / 路线比';
    $('batchTable').innerHTML=data.length ? table(headers,data) : '<p class="empty">没有符合条件的结果。</p>';
  }
  function ratioText(value) {
    return value==null?'':`A/C ${Number(value.toPrecision(3))}×`;
  }
  for (const el of $('batchTools').children) {
    if (saved[el.id]) el.value=saved[el.id];
    el.oninput=()=>{page=0;render();};
  }
  if ($('includeB')) {
    $('includeB').checked=!!saved.includeB;
    $('includeB').onchange=render;
  }
  $('batchPrev').onclick=()=>{page--;render();};
  $('batchNext').onclick=()=>{page++;render();};
  render();
  if (saved.focus) {
    $('batchSearch').focus({preventScroll:true});
    $('batchSearch').setSelectionRange(...saved.focus);
  }
}
function renderBudget() {
  const cut = state.report.performance.checkpoints[Number($('cut').value)];
  const total=state.report.cases.length;
  const keys=['A','C','B'].filter(k=>state.report.cases.some(row=>row[k]));
  const lines = keys.map(k=>{
    const counts=cut.groups[k];
    const proven=counts.proven_optimal;
    const found=counts.verified+counts.solver_reported;
    return `<div class="rate"><span>${batchGroupLabel(k,state.report.cases)}</span>
      <div class="bar"><span style="width:${100*proven/total}%"></span><span style="width:${100*(found-proven)/total}%"></span></div><div>${proven} / ${found} 例</div></div>`;
  });
  const pair = cut.pairs.A_C;
  const compared = keys.includes('A') && keys.includes('C');
  $('budget').innerHTML = '<p>绿条为已证最优，蓝条为其余已报解。右列为证优数 / 报解数。</p>' + lines.join('') +
    (compared?`<p>同一截点，双方已验解中 A 目标更优 ${pair.left_better} 例，持平 ${pair.tie} 例，C 目标更优 ${pair.right_better} 例。</p>`:'');
}


function drawReport(job) {
  const report=job.report;
  const rows=asCases(report);
  const running=job.status==='running';
  const repeat=rows.some(canReplay);
  const hasSnapshot=!running && state.runs.some(r=>r.id===job.id && r.supports_reuse);
  const pendingMessage=running?'正在求解，完成首例后显示统计。':
    hasSnapshot?'尚无完整算例报告。已保存的基线快照可在「高级设置 → 复用历史基线」中选择。':'还没有生成结果。';
  const pendingSetup=report?.jobs?`并行上限 ${fmt(report.effective_jobs ?? report.jobs)} 例 · 每例 ${fmt(report.workers)} 线程`:'';
  const lastCut = $('cut')?.value;
  const saved={};
  if ($('batchTools') && $('report').dataset.runId===job.id) {
    saved.analysis=$('performanceAnalysis');
    for (const el of $('batchTools').children) saved[el.id]=el.value;
    saved.page=Number($('batchPage').dataset.page);
    saved.includeB=$('includeB')?.checked;
    saved.details=$('compareDetails')?.open;
    const search=$('batchSearch');
    if (document.activeElement===search) saved.focus=[search.selectionStart,search.selectionEnd];
  }
  $('report').dataset.runId=job.id;
  $('report').dataset.done=running?'no':'yes';
  const expanded = $('jobLog')?.open;
  state.report = report;
  $('report').innerHTML = `<div class="row apart"><div><h2 class="run-id">${escapeHTML(job.id)}</h2>
    <p>${statusBadge(job.status)}　${job.completed} / ${job.total} 例 · ${new Date(job.created*1000).toLocaleString('zh-CN')}</p></div>
    <div class="row">${running?'<button id="stop" class="outlined danger">停止实验</button>':''}
      ${report?'<button class="outlined" id="download">导出 JSON</button>':''}
      ${!running && repeat?'<button class="primary" id="repeat">复用模型</button>':''}</div></div>
    ${report?.scope==='toy'?'<p>合成算例仅用于功能测试。'+(rows.length && rows.every(r=>r.candidate_source==='supplied_candidate')?'本次 C 组使用固定模型，未调用 GPT。':'')+'</p>':''}
    ${running && job.log ? `<p>${escapeHTML(job.log.trim().split('\n').at(-1))}</p>` : ''}
    ${running?`<progress value="${job.completed}" max="${job.total}"></progress>`:''}
    ${job.log?`<details id="jobLog" class="block" ${expanded||(!report?.cases && job.status==='failed')?'open':''}><summary>运行日志</summary><pre>${escapeHTML(job.log)}</pre></details>`:''}
    ${!rows.length?`<div class="empty">${pendingMessage}${pendingSetup?`<p>${pendingSetup}</p>`:''}</div>`:
      report.cases?drawAggregate(report,rows):`<div class="block">${groupDetail(report)}</div>`}`;
  if (report?.cases?.length) initBatch(rows,saved);
  if ($('performanceAnalysis')) initAnalysis(saved.analysis);
  if (saved.details && $('compareDetails')) $('compareDetails').open=true;
  if ($('cut')) {
    if (lastCut && Number(lastCut)<$('cut').options.length) $('cut').value=lastCut;
    $('cut').onchange=renderBudget;
    renderBudget();
  }
  if ($('stop')) $('stop').onclick=async()=>{
    if (!confirm('停止本次实验？已完成的算例结果将保留。')) return;
    try {
      await api(runPath(job.id)+'/stop',{});
      await showHistory();
    } catch(error) { showError(error); }
  };
  if ($('repeat')) $('repeat').onclick=async()=>{
    resetReuse();
    showNew();
    const names = rows.filter(canReplay).map(row=>row.instance);
    const demo = state.config.demo && names.length===1 && names[0]==='choice';
    const toy = state.config.toy && report.scope==='toy';
    if (demo || toy || state.scope==='toy' || names.some(name=>!state.rows.some(row=>row.instance===name))) {
      state.scope=demo?'demo':toy?'toy':'collection';
      switchControl('scope',state.scope);
      await loadCatalog();
    }
    $('search').value='';
    state.filteredTiers=[];
    state.page=0;
    await chooseMode('replay',job.id).catch(showError);
  };
  if ($('download')) $('download').onclick=async()=>{
    let full=report;
    if (report.compact) {
      try { full=(await api(runPath(job.id))).report; }
      catch (error) { showError(error); return; }
    }
    const link=document.createElement('a');
    const url=URL.createObjectURL(new Blob([JSON.stringify(full,null,2)],{type:'application/json'}));
    link.href=url;
    link.download=job.id+'.json';
    link.click();
    setTimeout(()=>URL.revokeObjectURL(url),1000);
  };
}
$('report').addEventListener('click', async event=>{
  const name=event.target.dataset.case;
  if (!name) return;
  try {
    const detail=await api(runPath(state.runId)+'/cases/'+encodeURIComponent(name));
    $('infoBody').innerHTML=groupDetail(detail);
    if (!$('info').open) $('info').showModal();
  } catch(error) {
    const row=state.report?.cases?.find(row=>row.instance===name);
    showError(row?.diagnostic || (row?.status==='MISSING_INPUT'?'未找到本地 MPS 文件':error));
  }
});
let renderVersion = 0;
async function showHistory(poll=false) {
  $('lessonsPane').hidden=true;
  $('lessonsTab').classList.remove('on');
  $('newPane').hidden=true;
  $('historyPane').hidden=false;
  $('newTab').classList.remove('on');
  $('historyTab').classList.add('on');
  const version = ++renderVersion;
  clearTimeout(state.poll);
  try {
    await loadRuns();
    if (version!==renderVersion) return;
    if (!state.runs.some(run=>run.id===state.runId)) state.runId=state.active || state.runs[0]?.id;
    renderHistory();
    if (!state.runId) {
      $('report').innerHTML='<div class="empty">从「新建实验」开始一次运行，也可以将已有的实验目录放入 runs/。</div>';
      return;
    }
    // Another experiment may be running. Leave this completed report and its open trace intact.
    if (poll===true && $('report').dataset.runId===state.runId && $('report').dataset.done==='yes') {
      if (state.active) state.poll=setTimeout(()=>showHistory(true),3000);
      return;
    }
    const job=await api(runPath(state.runId)+'?view=summary');
    if (version!==renderVersion) return;
    drawReport(job);
    if (state.active) state.poll=setTimeout(()=>showHistory(true),3000);
  } catch(error) { showError(error); }
}
function showNew() {
  ++renderVersion;
  clearTimeout(state.poll);
  $('lessonsPane').hidden=true;
  $('lessonsTab').classList.remove('on');
  $('newPane').hidden=false;
  $('historyPane').hidden=true;
  $('newTab').classList.add('on');
  $('historyTab').classList.remove('on');
  checkActive();
}
async function checkActive() {
  try {
    await loadRuns();
    if (state.active && !$('newPane').hidden) state.poll=setTimeout(checkActive,4000);
  } catch (error) { showError(error); }
}
$('runList').onclick=event=>{
  const button=event.target.closest('[data-run]');
  if (!button) return;
  state.runId=button.dataset.run;
  $('report').replaceChildren();
  showHistory();
};
$('newTab').onclick=showNew;
$('refresh').onclick=$('historyTab').onclick=showHistory;
$('status').onclick=()=>{state.runId=state.active;showHistory();};

// Only this review tab requests cards. No generation payload uses this data.
const topicNames = {
  overhead:'建模开销抵消提速',
  repaired:'修复后通过',request:'接口异常',generation:'生成错误',execution:'编译或求解错误',
  projection_row:'原约束违反',projection_domain:'原变量域',objective:'目标重算',checker:'官方验解',
  projection:'解映射',channel:'指示变量',conflict:'基线矛盾',audit:'审计失败',reference_conflict:'参考值矛盾',
  unresolved:'未决',unchanged:'模型未变',optimality_only:'保最优值',feasible_set:'保可行域',
  choice:'选择变量',cardinality:'计数约束',identity:'恒等映射',scheduling:'排程',circuit:'回路',all_different:'全异约束'
};
let lessonItems = [];
const topicName = tag => Object.hasOwn(topicNames,tag) ? topicNames[tag] : tag;
function selectedLessons() {
  const query = $('findLesson').value.trim().toLowerCase();
  const topic = $('topic').value;
  return lessonItems.filter(item => (!topic || item.card.tags.includes(topic)) &&
    (!query || JSON.stringify(item).toLowerCase().includes(query) ||
      item.card.tags.some(t=>topicName(t).includes(query))));
}
function renderLessons() {
  const visible=selectedLessons();
  $('exportLessons').disabled=!visible.length;
  $('lessonCount').textContent=`共 ${lessonItems.length} 条 · 显示 ${visible.length} 条 · 均待人工复核`;
  $('lessonList').innerHTML=visible.map(({run_id,card,path,created})=>{
    const tags=card.tags.map(tag=>`<span class="badge ${tag==='repaired'?'completed':'stopped'}">${escapeHTML(topicName(tag))}</span>`).join('');
    const rounds=card.attempts.map(a=>{
      const fields = [['本轮变化',a.change],['建模理由',a.justification],['解映射',a.mapping],['诊断',a.diagnostic]];
      return `<div class="trial"><strong>第 ${Number(a.attempt)} 轮 · ${label(a.status)} · 回验 ${escapeHTML(a.verification)}</strong>
        ${fields.filter(([,v])=>v).map(([k,v])=>`<p><b>${k}</b>　${escapeHTML(v)}</p>`).join('')}</div>`;
    }).join('');
    const source={live_llm:'在线生成',frozen_run:'冻结复测',supplied_candidate:'指定候选'}[card.candidate_source]||'历史实验';
    const advice=card.recommendations.map(note=>`<li>${escapeHTML(note)}</li>`).join('');
    const stamp=new Date(created*1000).toLocaleString('zh-CN');
    return `<details><summary><span>${escapeHTML(card.instance)}<small>${escapeHTML(source)} · ${card.attempts.length} 轮 · ${stamp}</small></span>${tags}</summary>
      ${card.provenance?.model?`<p>模型 ${escapeHTML(card.provenance.model)} · 时限 ${seconds(card.provenance.seconds)} · 线程 ${fmt(card.provenance.workers)}</p>`:''}
      <p>${escapeHTML(card.summary)}</p>${rounds}
      ${advice?`<h3>后续复核建议</h3><ul>${advice}</ul>`:''}
      <p>runs/${escapeHTML(path)}</p>
      <button class="link" data-review="${escapeHTML(run_id)}">打开原实验记录</button></details>`;
  }).join('') || '<div class="empty">没有匹配的经验。完成一次含 C 组的实验后，归档会出现在这里。</div>';
}
$('lessonList').onclick=event=>{
  if (!event.target.dataset.review) return;
  state.runId=event.target.dataset.review;
  showHistory();
};
$('findLesson').oninput=$('topic').onchange=renderLessons;
$('exportLessons').onclick=()=>{
  const bundle={artifact_type:'mipcp_postrun_lessons',items:selectedLessons()};
  const link=document.createElement('a');
  const url=URL.createObjectURL(new Blob([JSON.stringify(bundle,null,2)],{type:'application/json'}));
  link.href=url;
  link.download='mipcp-lessons.json';
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
};
$('lessonsTab').onclick=async()=>{
  const version=++renderVersion;
  clearTimeout(state.poll);
  $('newPane').hidden=$('historyPane').hidden=true;
  $('newTab').classList.remove('on');
  $('historyTab').classList.remove('on');
  $('lessonsTab').classList.add('on');
  $('lessonsPane').hidden=false;
  $('lessonList').textContent='正在读取已完成的归档…';
  $('exportLessons').disabled=true;
  try {
    const {items}=await api('lessons');
    if (version!==renderVersion) return;
    lessonItems=items.filter(({card})=>[card.tags,card.attempts,card.recommendations].every(Array.isArray));
    const old=$('topic').value;
    const topics=[...new Set(lessonItems.flatMap(({card})=>card.tags))];
    $('topic').innerHTML='<option value="">全部主题</option>'+topics.map(tag=>
      `<option value="${escapeHTML(tag)}">${escapeHTML(topicName(tag))}</option>`).join('');
    if (topics.includes(old)) $('topic').value=old;
    renderLessons();
  } catch(e) { $('lessonList').textContent=e.message; }
};
async function init() {
  const config=await api('config');
  state.config=config;
  $('satOption').disabled=!config.native_sat;
  state.tiers=config.tiers;
  $('demo').hidden=!config.demo;
  $('toy').hidden=!config.toy;
  if (config.demo && (!config.exists.index || !config.exists.instances)) {
    state.scope=config.toy?'toy':'demo';
    switchControl('scope',state.scope);
  }
  for (const k of paths) {
    state.paths[k]=(config.exists[k]||['index','instances'].includes(k)) ? config[k] : '';
  }
  $('baseUrl').value=config.base_url || '';
  $('model').value=config.llm_model || '';
  if (config.base_url===config.openai.base_url) $('wire').value=config.openai.wire_api;
  updateMode();
  await Promise.all([loadCatalog(),checkActive()]);
}
init().catch(showError);
