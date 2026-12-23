const $=id=>document.getElementById(id);
const make=(tag,txt,cls)=>{
 const n=document.createElement(tag);
 if(txt!=null)n.textContent=String(txt);
 if(cls)n.className=cls;
 return n;
};
const put=(id,txt)=>{if($(id).textContent!==String(txt))$(id).textContent=String(txt)};
const shown=x=>x==null||x===''?'—':String(x);
const seconds=x=>x==null?'—':x>0&&x<.001?'<0.001':Number(x).toFixed(x<1?3:2);
const pct=x=>x==null?'—':(100*x).toFixed(2)+'%';
const ratio=x=>x==null?'—':Number(x).toPrecision(3)+'×';
const yn=x=>x==null?'—':x?'是':'否';
const labels={OPTIMAL:'最优',INFEASIBLE:'不可行',UNKNOWN:'未定',FEASIBLE:'可行',ERROR:'错误',UNBOUNDED:'无界',COMPILE_INFEASIBLE:'编译矛盾',NO_SOLUTION:'无解可验',PASS:'通过',FAIL:'失败',MATCH:'吻合',CONSISTENT:'相容',NO_COMPARISON:'未比对',CONTRADICTION:'冲突',verified:'已回验',solver_reported:'仅求解器报告',no_incumbent:'未获解',unobserved:'未观测',excluded:'不计入',pending:'待运行',not_ready:'输入未就绪',failed:'失败或无效',conflict:'结论冲突',C_only:'仅 C 证毕',D_only:'仅 D 证毕',both:'双方证毕',neither:'均未证毕',unchanged:'存在未改写',optimality_only:'仅保最优',feasible_set:'保可行集',unknown:'类型未定',rows:'行',columns:'列',source:'附件'};
const label=k=>Object.prototype.hasOwnProperty.call(labels,k)?labels[k]:shown(k);
const badge=(text,cls='')=>make('span',text,'badge '+cls);
const codes=['both','C_only','D_only','neither'];
const selected=new Set();
let state=null,cut='300',first=true,online=false,busy=false,serial=0,stamp='',view=null,viewRequest=0,errorText='',isError=false;
let scope='fixed';
const sample=()=>state.rows.filter(r=>scope==='all'||Boolean(r.extra)===(scope==='extra'));
const report=()=>{
 const b=state.paired[cut];
 return scope==='all'||!b.by_cohort?.[scope]?b:{...b,...b.by_cohort[scope]};
};
const at=r=>report().rows[r.instance];
const mismatch=r=>Object.values(r.D?.alignment||{}).includes(false);
const linked=r=>['A','C'].filter(g=>r.history?.[g]).join('');
const tasks=(r,failed=false)=>r.ready?[...$('group').value].filter(g=>
 (g==='D'||(r.extra&&!r.history?.C))&&!(state.active===r.instance&&state.group===g)&&
 (failed?r[g]&&!r[g].valid:!r[g])):[];
const selectable=r=>tasks(r).length>0;
const api=()=>({base_url:$('base').value.trim(),model:$('model').value.trim(),wire:$('wire').value,key:$('key').value});
function grid(head,rows){
 const scroll=make('div',null,'scroll'),t=make('table'),tr=t.createTHead().insertRow();
 for(const key of head)tr.append(make('th',key));
 const body=t.createTBody();
 for(const row of rows){const line=body.insertRow();for(const x of row)line.insertCell().textContent=shown(x)}
 scroll.append(t);return scroll;
}
function note(){
 const msg=[...new Set([errorText,state?.notice].filter(Boolean))].join('\n');
 put('note',msg);$('note').hidden=!msg;$('note').classList.toggle('error',isError||Boolean(state?.notice));
}
function configure(){
 if(offline)return;
 const running=state?.running,locked=busy||!online||running||state?.preparing;
 for(const id of ['base','model','wire','key','mode','group','probe','openAdd'])$(id).disabled=locked;
 for(const button of document.querySelectorAll('#results .historyAction'))button.disabled=locked;
 $('context').disabled=locked||state?.locked;
 $('stop').disabled=!running||busy||!online||state.stopping;
 put('stop',state?.stopping?'正在等待当前任务结束':'当前任务后停止');
 const extended=$('context').value==='extended';
 put('contextHelp',(extended?'增强模式可按偏移或关键词查附件，和矩阵共用每轮 4 次额度。':'先给结构样本和可用资料，每轮最多补查 4 次 MPS 行列。')+(state?.locked?' 取材方式已锁定。':''));
 if(!state)return;
 const fixed=state.fixed_count??state.rows.length,extra=state.rows.length-fixed;
 for(const [k,id,title,count] of [['fixed','scopeFixed','固定样本',fixed],['extra','scopeExtra','手动追加',extra],['all','scopeAll','全部',state.rows.length]]){
   $(id).setAttribute('aria-pressed',String(scope===k));put(id,title+' '+count);
 }
 $('scopeExtra').disabled=!extra;$('scopeAll').disabled=!extra;
 $('mode').querySelector('option[value=pilot]').disabled=scope!=='fixed';
 $('groupField').hidden=scope==='fixed';
 $('dRules').hidden=$('group').value==='C';
 const check=$('recheckD');if(check)check.disabled=locked;
 put('runTitle',scope==='fixed'?'运行 D 组':scope==='extra'?'运行追加算例':'运行全部样本');
 put('scopeHint',scope==='fixed'?'沿用历史 C，只补 D。':scope==='extra'?'可逐例关联历史 A 或 C，自动补齐会跳过已关联的 C。':'合并展示两批样本，固定样本仍沿用历史 C。');
 for(const r of state.rows)if(!selectable(r))selected.delete(r.instance);
 put('picked','已选 '+selected.size);
 $('clear').disabled=!selected.size;
 const mode=$('mode').value;
 const pending=sample().filter(r=>tasks(r,mode==='failed').length &&
   (mode!=='selected'||selected.has(r.instance))&&(mode!=='pilot'||state.pilot.includes(r.instance)));
 const names=pending.map(r=>r.instance);
 const counts={C:0,D:0};
 for(const r of pending)for(const g of tasks(r,mode==='failed'))counts[g]++;
 const verbs={pilot:'开始试跑',selected:'运行所选',all:'运行待办',failed:'重试失败项'};
 put('start',verbs[mode]+' · '+names.length+' 例');
 $('start').disabled=locked||!names.length;
 const tips={pilot:'每档优先选一例。',all:'跳过已返回项，失败项单独重试。',selected:'仅运行勾选的待办，切换筛选保留勾选。',failed:'新建提交并保留旧目录，按最新提交计分。'};
 const skipped=pending.filter(r=>r.history?.C).length;
 put('modeHelp',tips[mode]+(names.length?' 本次 C '+counts.C+' 项，D '+counts.D+' 项。':'')+
   (skipped&&$('group').value==='CD'?' 其中 '+skipped+' 例已关联历史 C，只补 D。':'')+
   (names.length&&names.length<=4?' '+names.join('、'):names.length?' 预览与连通测试不会提交算例。':' 当前范围无可运行项。'));
}
function metrics(){
 const {summary:s,strata,aligned}=report(),n=s.planned,finished=n-s.pending-s.not_ready;
 for(const sec of ['60','300'])$('s'+sec).setAttribute('aria-pressed',String(cut===sec));
 $('count').replaceChildren(make('b',s.paired+' / '+n),' 有效配对');
 put('counts','待运行 '+s.pending+' · 缺输入 '+s.not_ready+' · 失败 '+s.failed+' · 冲突 '+s.conflict);
 $('done').style.width=(n?100*s.paired/n:0)+'%';
 $('issues').style.width=(n?100*(s.failed+s.conflict)/n:0)+'%';
 put('stage',offline?'只读预览 · 本页不检查办公机文件。点开算例可查历史 C 模型、变量映射和改写理由。':state.stage);
 const historical=sample().filter(r=>at(r).C.proof).length;
 if(offline){
  $('frozen').hidden=false;
  put('frozenHelp',cut+' 秒截点 · 本表覆盖全部历史 C，不参与右侧尚未形成的配对。');
  const historyRows=['P1','P2','P3','P4','合计'].map(k=>{
   const sample=state.rows.filter(r=>k==='合计'||r.tier===k).map(r=>at(r).C);
   return [k,sample.length,sample.filter(p=>p.proof==='OPTIMAL').length,
      sample.filter(p=>p.proof==='INFEASIBLE').length,sample.filter(p=>!p.proof).length];
  });
  $('frozenTable').replaceChildren(grid(['档位','例数','最优','不可行','未证毕'],historyRows));
 }
 put('scope',scope==='fixed'?'固定 '+n+' 例 · 历史 C 在 '+cut+' 秒内证毕 '+historical+' 例。'+(offline?'本页尚无 D 成绩。':'D 已返回 '+finished+' 例。'):
   (scope==='extra'?'手动追加':'全部样本')+' '+n+' 例 · '+cut+' 秒截点 · C 有记录 '+sample().filter(r=>r.C).length+' 例，D 有记录 '+sample().filter(r=>r.D).length+' 例。追加样本中 '+sample().filter(r=>r.history?.C).length+' 例关联历史 C。');
 $('compare').replaceChildren();
 for(const [arm,name] of [['C','改写 CP'],['D','改写 MIP']]){
  const row=make('div',null,'compareRow '+arm.toLowerCase()),bar=make('div',null,'meter'),fill=make('i');
  const k=s[arm+'_proved'];fill.style.width=(s.paired?100*k/s.paired:0)+'%';
  bar.append(fill);row.append(make('span',arm+' · '+name+' 证毕'),bar,make('strong',s.paired?k+' / '+s.paired:'—'));
  $('compare').append(row);
 }
 $('outcomes').replaceChildren();
 for(const key of codes){
  const b=make('button');b.append(make('strong',s.paired?s[key]:'—'),label(key));
  b.title='筛选'+label(key)+'的算例';b.disabled=!s[key];
  b.onclick=()=>{$('search').value='';$('tier').value='';$('filter').value=key;drawRows();$('list').scrollTop=0;$('list').scrollIntoView({block:'nearest'})};
  $('outcomes').append(b);
 }
 put('time',s.matched_times?'共同证毕可计时 '+s.matched_times+' 例，C 更快 '+s.C_faster+'，D 更快 '+s.D_faster+'，持平 '+s.tie+'。D / C 时间几何均值 '+ratio(s.geomean_D_over_C)+'，大于 1 表示 C 更快。':s.paired?'当前无共同证毕且时间可用的算例，暂不计算时间比。':'两组均有效后才统计配对。未运行、缺输入、失败和冲突都不判输赢。');
 put('hint',s.paired?'双方保可行集 '+s.feasible_set+' · 仅保最优 '+s.optimality_only+' · 存在未改写 '+s.unchanged+' · 类型未定 '+s.unknown:'查看证毕、保最优和未证毕的统计规则');
 const v=s.neither_verified;
 const strataRows=['feasible_set','optimality_only','unchanged','unknown'].map(k=>[label(k),strata[k].paired,strata[k].C_proved,strata[k].D_proved]);
 $('strata').replaceChildren(grid(['分层','配对','C 证毕','D 证毕'],strataRows));
 $('strata').append(make('p','仅 C 证毕中，最优 '+s.C_only_optimal+'，不可行 '+s.C_only_infeasible+'。仅 D 证毕中，最优 '+s.D_only_optimal+'，不可行 '+s.D_only_infeasible+'。'));
 if(aligned)$('strata').append(make('p','另看规范模型、结构摘要指纹与资料数均一致的 '+aligned.paired+' 对，其中 C 证毕 '+aligned.C_proved+'，D 证毕 '+aligned.D_proved+'。'));
 const ranks=[['objective','目标'],['bound','界'],['gap','Gap']].map(([k,name])=>{const q=s['neither_'+k];return [name,q.C,q.D,q.tie,q.unranked]});
 $('open').replaceChildren(grid(['指标','C 优','D 优','持平','缺比较值'],ranks));
 if(v)$('open').append(make('p','有回验解的算例中，双方 '+v.both+'，仅 C '+v.C_only+'，仅 D '+v.D_only+'。双方均无回验解 '+v.neither+'。'));
 const extra=sample().filter(mismatch).length;
 const validD=sample().filter(r=>r.D?.valid);
 const previous=validD.filter(r=>r.D.d_validation==='source_v2').length;
 const rechecked=validD.filter(r=>r.D.rechecked).length;
 put('versionInfo',offline?'':'有效 D 中，沿用旧版 '+previous+' 例，本地复检 '+rechecked+' 例，新版生成 '+(validD.length-previous-rechecked)+' 例。配对合并统计，导出可按验证版本区分。');
 put('inputInfo','C 与 D 的任务提示、建模语言限制和求解器不同。可核对的输入出现差异 '+extra+' 例。资料数量相同不能保证内容一致。新生成的两组还会核对首轮用户消息和可查附件指纹。关联的历史 C 缺少某个截点时只比较可用截点。已知模型标识不同的 C 与 D 不计入配对。'+(state.context==='extended'?'本批启用扩展查阅，可按需获取附件内容。':''));
 put('foot',offline?'只读历史快照 · 运行、取材预览和新结果导出请使用办公机工作台。':state.check+' · 批次 '+state.tag+' · '+state.root+' · 导出包含整个批次，CSV 的 cohort 列区分固定样本与追加算例。');
}
function visible(){
 const q=$('search').value.trim().toLowerCase(),tier=$('tier').value,f=$('filter').value;
 return sample().filter(r=>(!q||[r.instance,r.id,r.history?.A?.original,r.history?.C?.original].join(' ').toLowerCase().includes(q))&&(!tier||r.tier===tier)&&
  (!f||at(r).code===f||(codes.includes(at(r).code)&&at(r).stratum===f)||(f==='mismatch'&&mismatch(r))||
    (f==='recheck'&&r.D?.can_recheck&&r.ready)||(f==='flat_zinc'&&r.D?.failure_stage==='flat_zinc')));
}
function mark(items){
 const n=items.filter(selectable),k=n.filter(r=>selected.has(r.instance)).length;
 $('toggle').checked=n.length>0&&k===n.length;$('toggle').indeterminate=k>0&&k<n.length;
 $('toggle').disabled=!n.length;$('selectAll').disabled=n.length===k;
}
function choose(value){
 for(const r of visible())if(selectable(r)){if(value)selected.add(r.instance);else selected.delete(r.instance)}
 $('mode').value='selected';drawRows();configure();
}
function routeCell(td,row,arm){
 const p=at(row)[arm],run=row[arm];
 if(arm===state.group&&state.active===row.instance){td.append(badge('运行中','dual'));return}
 if(!run){td.append(make('span',offline?'尚未运行':row.ready?'待运行':'未就绪','muted'));return}
 if(arm==='C'&&row.history?.C&&p.incumbent_status==null){td.append(badge('缺少截点'));return}
 if(!run.valid){
  const issue=run.guard_issue;
  if(run.can_recheck&&row.ready){
   td.append(badge('旧版拦截','fail'),make('small',issue.keyword+' · 可复检'));
   td.title=run.reason;
  }else if(run.failure_stage==='flat_zinc'){
   td.append(badge('无法转为 MIP','fail'),make('small',run.flat_primitive||'FlatZinc'));
   td.title=run.reason;
  }else if(issue){
   td.append(badge('建模检查未通过','fail'),make('small',issue.keyword+' · 第 '+issue.line+' 行'));
   td.title=run.reason;
  }else if(run.failure_stage==='minizinc'||run.failure_stage==='source'){
   td.append(badge(run.failure_stage==='minizinc'?'编译失败':'建模检查未通过','fail'));
   td.title=run.reason;
  }else td.append(badge('无效','fail'),make('small',label(run.status)));
  return;
 }
 if(p.proof)td.append(badge(label(p.proof),arm.toLowerCase()),' '+(p.proof_seconds==null?'':seconds(p.proof_seconds)+' s'));
 else{
  td.append(badge(p.objective==null?'未证毕':p.incumbent_status==='verified'?'有回验解':'有报告解'));
  if(p.objective!=null)td.append(make('small','目标 '+p.objective));
 }
 if(run.rechecked)td.append(make('small','已复检旧候选','linkedMark'));
}
function drawRows(){
 if(!state)return;
 const items=visible(),body=$('results'),frag=document.createDocumentFragment();
 for(const r of items){
  const n=r.instance,p=at(r),tr=make('tr');
  const tick=make('input');tick.type='checkbox';tick.disabled=!selectable(r);tick.checked=selected.has(n);
  tick.setAttribute('aria-label','勾选 '+n);
  tick.onchange=()=>{if(tick.checked)selected.add(n);else selected.delete(n);tr.classList.toggle('selected',tick.checked);$('mode').value='selected';mark(items);configure()};
  tr.classList.toggle('selected',tick.checked);
  const cell=tr.insertCell();cell.setAttribute('data-run','');cell.append(tick);
  const name=make('button',n,'plain name');name.title=n;name.onclick=()=>show(r,'metrics');
  const identity=tr.insertCell();
  identity.append(name,make('small',(r.extra?'追加 · ':'')+r.id+' · '+r.matrix.n_variables.toLocaleString()+' 变量'));
  if(linked(r))identity.append(make('small',[r.history.C&&'沿用历史 C',r.history.A&&'历史 A 参照'].filter(Boolean).join(' · '),'linkedMark'));
  tr.insertCell().textContent=r.subtier||r.tier;
  for(const arm of ['C','D'])routeCell(tr.insertCell(),r,arm);
  const verdict=tr.insertCell();
  verdict.append(badge(label(p.code),({conflict:'fail',failed:'fail',C_only:'c',D_only:'d',both:'dual'})[p.code]));
  if(mismatch(r)){
   const difference=make('small',inputDifference(r),'error');
   difference.title=difference.textContent;verdict.append(difference);
  }
  else if(codes.includes(p.code))verdict.append(make('small',label(p.stratum)));
  tr.insertCell().textContent=ratio(p.D_over_C);
  tr.insertCell().textContent=shown(r.C?.lookups)+' / '+shown(r.D?.lookups);
  const op=tr.insertCell(),detail=make('button',!offline&&r.ready&&r.D?.can_recheck?'详情与复检':'详情','plain');detail.onclick=()=>show(r,'metrics');op.append(detail);
  if(!offline&&r.ready){const inspect=make('button','预览','plain');inspect.title='仅解析首轮材料，不请求 API';inspect.disabled=state.running;inspect.onclick=()=>show(r,'input');op.append(inspect)}
  if(!offline&&r.extra){
   const historyButton=make('button',linked(r)?'管理历史':'关联历史','plain historyAction');
   historyButton.setAttribute('aria-label',historyButton.textContent+' · '+n);
   historyButton.disabled=busy||!online||state.running||state.preparing;
   historyButton.onclick=()=>openHistory(n);op.append(historyButton);
  }
  frag.append(tr);
 }
 body.replaceChildren(frag);mark(items);
 put('nrows',items.length+' / '+sample().length);
 put('tableInfo',cut+' 秒截点 · 时间比仅用于共同证毕。补查按全部候选累计。筛选只影响表格。');
 $('empty').hidden=items.length>0;
}
function draw(force=false){
 $('live').className='status on';put('live',offline?'只读模式':state.running?'运行中':state.preparing?'处理中':'服务在线');
 if(first){$('base').value=state.base_url||'';$('wire').value=state.wire||'chat';$('model').value=state.model||'';first=false}
 if(state.locked)$('context').value=state.context;
 configure();note();
 const ver=[scope,state.group,state.rows.length,state.stage,state.active,state.running,state.locked,state.paired['300'].summary.paired,cut,
    JSON.stringify(state.rows.filter(r=>r.extra).map(r=>r.history))].join('|');
 if(force||ver!==stamp){stamp=ver;metrics();drawRows()}
}
async function post(path,body){
 const response=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Local-Token':token},body:JSON.stringify(body)});
 const data=await response.json();
 if(!response.ok||!data.ok)throw new Error(data.message||'请求失败，请刷新页面。');
 return data;
}
async function refresh(force=false){
 const key=++serial;
 try{
  const response=await fetch('/state',{cache:'no-store',signal:typeof AbortSignal.timeout==='function'?AbortSignal.timeout(12000):undefined});
  if(!response.ok)throw new Error();
  const data=await response.json();if(key!==serial)return;
  online=true;state=data;draw(force);
 }catch(e){
  if(key!==serial)return;
  online=false;put('live','已断开，正在重连');$('live').className='status error';configure();
 }
}
async function action(path,data){
 if(busy||offline)return;
 busy=true;errorText='';isError=false;configure();note();
 if(path==='/probe'){put('note','正在发送固定 JSON 连通测试，不包含算例。');$('note').hidden=false}
 try{
  const res=await post(path,data);errorText=res.message;
  if(path==='/start'){$('key').value='';if(data.mode==='selected')selected.clear()}
 }catch(e){errorText=e.message||'未收到服务确认，请先检查运行进度。';isError=true}
 finally{data.key='';busy=false;await refresh(true);note()}
}
function block(title,data,open=false){
 const d=make('details');d.open=open;
 d.append(make('summary',title),make('pre',typeof data==='string'?data:JSON.stringify(data,null,2)));return d;
}
const inputLabels={main_sha256:'规范模型',summary_sha256:'结构摘要',files:'资料数量',first_task_sha256:'首轮用户消息',sha256:'可查附件'};
function alignment(a){
 return Object.keys(a||{}).map(k=>inputLabels[k]+(a[k]?'一致':'不同')).join(' · ')||'暂无可核对的 C 输入';
}
function inputDifference(r){
 const c=r.history?.C?.sampling?.files??r.C?.sampling?.files??r.history_files,d=r.D?.sampling?.files;
 return Object.entries(r.D?.alignment||{}).filter(([,ok])=>ok===false).map(([k])=>
  k==='files'&&c!=null&&d!=null?'资料数量不同（C '+c+' / D '+d+'）':inputLabels[k]+'不同').join('、');
}
function historySource(meta,heading){
 const box=make('div',null,'historySource');
 box.append(make('strong',heading+' · 原算例 '+shown(meta.original)),
            make('p',[meta.source,'来源批次 '+shown(meta.batch),meta.match].filter(Boolean).join(' · '),'sub'));
 const facts=[meta.model&&'改写模型 '+meta.model,meta.limit!=null&&'预算 '+meta.limit+' 秒',
              meta.report_sha256&&'记录指纹 '+meta.report_sha256.slice(0,12),
              meta.linked_at&&'关联时间 '+meta.linked_at].filter(Boolean);
 if(facts.length)box.append(make('p',facts.join(' · '),'muted'));
 return box;
}
function pairHint(meta,row){
 const current=state.locked?state.model:$('model').value.trim();
 const context=state.locked?state.context:$('context').value;
 const issues=[];
 if(meta.model&&current&&current!==meta.model)issues.push('模型标识不同');
 if(meta.protocol?.context&&meta.protocol.context!==context)issues.push('取材方式不同');
 const notes=[issues.length?issues.join('、')+'，历史 C 可查看，与当前设置下的 D 不计入配对。':
  '历史 C 仅在输入、取材和求解设置可比的有效截点与 D 配对。'];
 if(row){
  if(state.paired['60'].rows[row.instance].C.incumbent_status==null)notes.push('历史 C 缺少 60 秒截点。');
  if(!meta.sampling?.sha256||!meta.sampling.first_task_sha256)notes.push('旧记录缺少完整采样指纹，无法确认全部附件一致。');
 }
 return notes.join(' ');
}
function rowsDetail(r,out){
 const p=at(r),a=r.A?.snapshots?.find(x=>Number(x.seconds)===Number(cut))||{};
 if(!offline&&r.ready&&r.D?.can_recheck){
  const box=make('div',null,'historySource'),btn=make('button','本地复检并求解 D','primary');
  btn.id='recheckD';btn.disabled=busy||!online||state.running||state.preparing;
  btn.onclick=()=>{$('detail').close();action('/recheck',{instance:r.instance,submission:r.D.submission})};
  box.append(make('strong','复用旧版拦截的 '+r.D.guard_issue.keyword+' 候选'),
     make('p','仅处理本例 D 的末轮模型，不调用 API。核对原始回复后重新展平，通过才启动 HiGHS。限时 300 秒，保留原目录，按最新提交计分。','sub'),btn);
  out.append(box);
 }
 const points=[p.C,p.D,{proof:a.proof_status,objective:a.original_objective,bound:a.original_bound,gap:a.relative_gap,incumbent_status:a.incumbent_status}];
 const runs=[r.C,r.D,r.A],data=[];
 const add=(k,fn)=>data.push([k,...runs.map((g,i)=>g?fn(g,points[i],i):null)]);
 add(cut+' 秒内证毕',(g,q)=>!g.valid?'无效':q.incumbent_status==null&&!q.proof?'缺少截点':label(q.proof||'未证毕'));
 add('原单位目标',(_,q)=>q.objective);add('解的来源',(_,q)=>label(q.incumbent_status));
 add('原单位界',(_,q)=>q.bound);add('相对 Gap',(_,q)=>q.incumbent_status==='verified'?pct(q.gap):'—');
 add('证明时刻 / 秒',(_,q)=>seconds(q.proof_seconds));
 add('最终状态',g=>label(g.status));add('末次总计时 / 秒',g=>seconds(g.seconds));
 if(r.history?.A){
  add('最终目标（原单位）',g=>g.original_objective);
  add('最终界（原单位）',g=>g.original_bound);
 }
 add('后端求解 / 秒',g=>seconds(g.solve_seconds));add('展平 / 秒',g=>seconds(g.flatten_seconds));
 add('MPS 导出 / 秒',g=>seconds(g.export_seconds));add('LLM 累计 / 秒',g=>seconds(g.generation_seconds));
 add('原模型回验',g=>label(g.verification));add('Checker 接受',g=>yn(g.checker));
 add('参考值核对',g=>label(g.reference));add('改写声明',g=>label(g.kind));add('源码有变化',g=>yn(g.changed));add('候选次数',g=>g.attempt);
 const reason=p.reason||'';
 out.append(make('p',label(p.code)+' · '+cut+' 秒截点'+(reason?' · '+reason:''),'sub'),
    r.extra&&!r.A?grid(['指标',r.history?.C?'C · 历史 CP':'C · 改写 CP','D · 改写 MIP'],data.map(line=>line.slice(0,3))):
    grid(['指标',r.history?.C?'C · 历史 CP':'C · 改写 CP','D · 改写 MIP','A · 原 MIP（参照）'],data));
 if(p.code==='neither')out.append(make('p','目标、界、Gap 的比较结果依次为 '+[p.objective_winner,p.bound_winner,p.gap_winner].map(x=>x==='tie'?'持平':x?x+' 优':'缺比较值').join('、')+'。','sub'));
 if(r.extra)out.append(make('p','追加来源 · '+(r.origin==='upload'?'本机选取文件':r.indexed?'instances 目录及可用索引':'instances 目录，仅矩阵')+'。'+(r.history?.C?'已跳过本批 C 的生成与求解。':'本批 C 和 D 独立生成。'),'muted'));
 if(r.history?.A)out.append(historySource(r.history.A,'历史 A · 仅供参照'));
 if(r.history?.C)out.append(historySource(r.history.C,'历史 C · 已关联'),make('p',pairHint(r.history.C,r),'sub'));
 if(r.extra&&r.C?.sampling&&!r.history?.C)out.append(make('p','C 第 '+r.C.submission+' 次提交 · 补查 '+r.C.lookups+' 次。','sub'));
 if(r.D?.sampling)out.append(make('p','D 第 '+r.D.submission+' 次提交 · '+alignment(r.D.alignment)+' · 补查 '+r.D.lookups+' 次。','sub'));
 if(r.D?.d_validation){
  const d=r.D,c=d.compiled;
  const route=d.rechecked?'本地复检旧候选，沿用原模型调用和生成耗时':d.d_validation==='source_v2'?'旧版记录，保留当时的检查结果':'新版生成，按 FlatZinc 检查线性可转换性';
  out.append(make('p','D · '+route+(d.helpers?.length?' · 自定义 '+d.helpers.join('、'):'')+'。','sub'));
  if(c?.n_flat_constraints!=null)out.append(make('p','FlatZinc 共 '+c.n_flat_constraints+' 条约束，转换为 MIP 后有 '+c.nrows+' 行、'+c.ncols+' 列，其中整数列 '+c.n_integer+'。','sub'));
 }
 if(r.D?.sampling&&!r.extra)out.append(make('p','历史 C 仅记录了规范模型、结构摘要的指纹和资料数量，无法核对附件全文。上述取材检查与原模型解回验分别统计。','muted'));
 if(r.C?.reason||r.D?.reason||r.reason)out.append(make('p',[r.C?.reason&&'C · '+r.C.reason,r.D?.reason&&'D · '+r.D.reason,r.reason].filter(Boolean).join('\n'),'notice error'));
 out.append(make('p','截点之后的终态和总耗时只用于诊断。C 与 D 的解通过回验，也仍需核对未删去更好解的理由。','muted'));
}
function trialError(out,trial){
 if(!trial.reason)return;
 out.append(make('p',trial.reason,'notice error'));
 const issue=trial.guard_issue;
 if(!issue||!trial.model)return;
 const line=issue.line,lines=trial.model.split(/\r\n?|\n/);
 if(!Number.isInteger(line)||line<1||line>lines.length)return;
 const start=Math.max(0,line-2);
 const text=lines.slice(start,line+1).map((s,i)=>(start+i+1)+'  '+s).join('\n');
 out.append(block('被拦截的候选模型片段 · '+issue.keyword,text,true));
}
function modelDetail(data,out,r){
 const fresh=r.extra&&!r.history?.C;
 const duo=make('div',null,'duo');
 for(const arm of ['C','D']){
  const col=make('section'),c=arm==='C',item=c?data.C:data.D?.at(-1),claim=c?item?.claim:item;
  col.append(make('h3',c?(fresh?'C · 本次 CP 改写':'C · 历史 CP 改写'):'D · 本次 MIP 改写',arm.toLowerCase()));
  if(c&&r.history?.C)col.append(historySource(r.history.C,'已关联'));
  if(!claim)col.append(make('p',c&&!fresh?'没有匹配的历史改写材料。':'暂无改写材料。','muted'));
  else{
   col.append(make('p',label(claim.kind)+' · '+(c&&!fresh&&item.queries?.length?'各轮补查 '+item.queries.join(' / ')+' 次':'末次候选'),'sub'));
   if(claim.justification)col.append(make('p',claim.justification));
   if(claim.mapping)col.append(block('变量映射',claim.mapping));
   trialError(col,item);
   if(item.model)col.append(block('完整 MiniZinc 模型',item.model));
  }
  duo.append(col);
 }
 out.append(make('p','先检查原始 x 的投影和目标是否保持，再检查扩展可行性或最优解保留条件。以下为模型的改写声明。','muted'),duo);
}
function traceDetail(data,out){
 if(!data.D?.length&&!data.C_trials?.length){out.append(make('p','本批次尚无调用记录。'));return}
 for(const [g,list] of [['C',data.C_trials],['D',data.D]])(list||[]).forEach((trial,index)=>{
  const stats=trial.interaction||{},usage=stats.usage||{};
  out.append(make('h3',g+' · 候选 '+(index+1)+' · '+label(trial.status)));
  if(trial.rechecked)out.append(make('p','本地复检沿用下方原始调用，未新增 LLM 请求。','sub'));
  if(trial.helpers?.length)out.append(make('p','声明了 '+trial.helpers.join('、')+'。','sub'));
  out.append(make('p','调用 '+shown(stats.calls)+' 次 · HTTP 请求 '+shown(stats.http_attempts)+' 次 · 补查 '+shown(stats.lookups)+' 次 · 输入 / 输出 token '+shown(usage.input_tokens)+' / '+shown(usage.output_tokens),'muted'));
  trialError(out,trial);
  for(const [j,call] of (trial.calls||[]).entries()){
   const q=stats.queries?.[j],extra=q?' · 查'+label(q.kind)+' · 返回 '+shown(q.result_chars)+' 字符':'';
   if(call.input)out.append(block('第 '+(j+1)+' 次请求'+extra,call.input));
   if(call.output)out.append(block('第 '+(j+1)+' 次回复',call.output));
  }
  out.append(make('p','页面仅展示本次提交，较长内容可能截断。完整记录保留在工作目录。','muted'));
 });
}
async function renderDetail(tab,arm='D'){
 const id=++viewRequest,r=state.rows.find(x=>x.instance===view),out=$('content');
 for(const item of ['metrics','models','input','trace'])$(item).setAttribute('aria-pressed',String(tab===item));
 out.replaceChildren();out.scrollTop=0;
 if(tab==='metrics')return rowsDetail(r,out);
 if(tab==='input'&&arm==='C'&&r.history?.C){out.append(make('p','已关联历史 C，仅支持预览本批 D 的提示。'));return}
 if(tab==='input'&&!r.ready){out.append(make('p',r.reason||'未找到原始 MPS 文件。'));return}
 if(tab==='input'&&state.running){out.append(make('p','运行中暂不解析新输入，避免干扰求解计时。可在调用记录里查看已完成的请求。'));return}
 out.append(make('p',tab==='input'?'正在本机核对 MPS、DZN 和首轮取材。没有请求模型。':'正在读取本机记录…','sub'));
 try{
  const data=offline?{C:offline.review[r.instance],D:[]}:
   await post(tab==='input'?'/preview':'/detail',{instance:r.instance,group:arm,context:$('context').value});
  if(id!==viewRequest)return;
  out.replaceChildren();
  if(tab==='models')return modelDetail(data,out,r);
  if(tab==='trace')return traceDetail(data,out);
  if(arm==='D')out.append(make('p','预览下一次生成的 D 提示。旧提交实际使用的提示见「调用记录」。本地复检不重新生成。','muted'));
  const t=data.task,s=data.sampling,ext=s.context==='extended';
  if(r.extra&&!r.history?.C){
   const bar=make('div',null,'switch');
   for(const g of ['C','D']){
    const button=make('button',g==='C'?'C · CP 提示':'D · MIP 提示');
    button.setAttribute('aria-pressed',String(g===arm));button.onclick=()=>renderDetail('input',g);bar.append(button);
   }
   out.append(bar);
  }
  out.append(make('h3',arm+' · '+(ext?'增强取材':r.extra?'标准取材':'对齐历史 C')+' · 首轮任务约 '+s.task_chars.toLocaleString()+' 字符'),
   make('p',r.history?.C?'已关联历史 C，仅预览本批 D 的提示。':r.extra?'两组读取相同的原始数据，分别使用 CP 和 MIP 改写提示。':alignment(data.alignment)+'。资料数量相同不代表内容一致。','sub'),
   make('p','DZN '+s.data_bytes.toLocaleString()+' 字节，'+(s.data_coverage==='complete'?'全文发送':'首轮发送结构样本，求解使用全部数据')+'。资料 '+s.files+' 份，采样 '+s.sampled_chars+' / '+s.available_chars+' 字符，部分展示 '+s.partial_files+' 份。'),
   make('p','可补查 MPS 行列'+(ext&&s.files?'和列出的附件':'')+'，每个候选最多 4 次。此处没有向 API 发送数据。','muted'),
   block('结构摘要与样本',t.summary,true),block('规范 MiniZinc 主模型',t.canonical_model),
   block('DZN 取样信息',t.instance_data),block('已过滤的辅助资料',t.supplemental_evidence),
   block('查询规则',t.lookup),block('系统提示',data.system),block('首轮用户消息',t));
 }catch(e){if(id===viewRequest)out.replaceChildren(make('p',e.message,'error'))}
}
function show(r,tab){
 view=r.instance;put('title',r.instance);
 put('info',[r.id,r.subtier,r.matrix.sense==='max'?'最大化':'最小化',r.matrix.n_variables+' 变量',r.matrix.n_constraints+' 约束',r.matrix.n_nonzeros+' 非零元'].join(' · '));
 $('detail').showModal();renderDetail(tab);
}

// History selection stays in memory. Only the final confirmation changes the campaign.
let historyInstance=null,historyCandidates=[],historyDecision=null;
const historyRow=()=>state.rows.find(r=>r.extra&&r.instance===historyInstance);
const armText=arms=>arms==='AC'?'A + C':arms;
function historyMessage(text='',error=false){
 put('historyStatus',text);$('historyStatus').hidden=!text;
 $('historyStatus').classList.toggle('error',error);
}
function historyLock(flag){
 busy=flag;configure();
 for(const key of ['closeHistory','historyScan','historyFile','historyChoice','historyBack','historyApply','historyLink','historyUnlink'])$(key).disabled=flag;
 for(const key of ['linkArms','unlinkArms'])$(key).disabled=flag||$(key).options.length<2;
}
function armOptions(id,arms){
 const select=$(id);select.replaceChildren();
 for(const value of arms==='AC'?['AC','A','C']:[...arms]){
  const opt=make('option',value==='AC'?'A + C · 两组':value==='A'?'A · 原 MIP 参照':'C · 历史 CP');
  opt.value=value;select.append(opt);
 }
 select.disabled=select.options.length<2;
}
function currentHistory(){
 const r=historyRow(),arms=linked(r);
 put('historyTitle',arms?'管理历史':'关联历史');
 put('historyTarget',r.instance+' · 当前批次 '+state.tag);
 $('linkedSection').hidden=!arms;$('linkedList').replaceChildren();
 for(const g of arms){
  const box=historySource(r.history[g],g==='A'?'A · 仅作参照':'C · 已跳过本批 C');
  if(g==='C')box.append(make('p',pairHint(r.history[g],r),'sub'));
  $('linkedList').append(box);
 }
 armOptions('unlinkArms',arms);
 const protectedC=Boolean(r.C&&!r.history?.C);
 const guard=[protectedC&&'本批已有 C 记录，不能覆盖。',!r.ready&&'输入未就绪，暂时无法关联新记录。'].filter(Boolean).join(' ');
 put('historyGuard',guard);$('historyGuard').hidden=!guard;
 $('historySources').hidden=!r.ready||Boolean(r.history?.A&&(protectedC||r.history?.C));
}
function openHistory(name){
 if(offline||busy||!online||state.running||state.preparing)return;
 historyInstance=name;historyCandidates=[];historyDecision=null;
 $('historyFile').value='';$('historyChoice').replaceChildren();
 $('historyBrowse').hidden=false;$('historyConfirm').hidden=true;
 $('historyCandidates').hidden=true;$('historyIssues').hidden=true;
 historyMessage();currentHistory();historyLock(false);
 $('historyDialog').showModal();$('historyDialog').scrollTop=0;
}
const selectedHistory=()=>historyCandidates[$('historyChoice').selectedIndex];
function availableArms(r,opt){
 return ['A','C'].filter(g=>opt?.arms?.includes(g)&&!r[g]&&!r.history?.[g]).join('');
}
function historyPreview(){
 const opt=selectedHistory(),r=historyRow(),out=$('historyPreview');
 out.replaceChildren();if(!opt)return;
 const arms=availableArms(r,opt),rows=[];
 out.append(historySource(opt,'候选记录'));
 for(const g of ['A','C']){
  const item=opt[g];
  if(item)rows.push([g,label(item.status),item.objective,seconds(item.seconds),item.limit]);
 }
 if(rows.length)out.append(grid(['组别','最终状态','目标','耗时 / 秒','预算 / 秒'],rows));
 const info=make('p',null,'historyState');
 if(opt.arms.includes('A'))info.append(badge(r.history?.A?'A 已关联':'A 仅作参照'));
 const hasC=opt.arms.includes('C');
 info.append(badge(!hasC?'无可配对的 C':r.history?.C?'C 已关联':r.C?'本批 C 受保护':'C 可关联',arms.includes('C')?'c':''));
 out.append(info);
 if(arms.includes('C'))out.append(make('p',pairHint(opt),'sub'));
 if(opt.notice)out.append(make('p',opt.notice,'notice'));
 if(!arms)out.append(make('p','没有可新增的组别。本批已有的 C 不能覆盖。已关联的历史结果须先解除才能更换。','muted'));
 armOptions('linkArms',arms);$('historyLinkActions').hidden=!arms;
}
async function findHistory(file){
 if(busy||!historyInstance)return;
 historyLock(true);historyCandidates=[];$('historyChoice').replaceChildren();
 $('historyCandidates').hidden=true;$('historyIssues').hidden=true;
 historyMessage(file?'正在本机核对 JSON 文件…':'正在扫描本机历史批次…');
 try{
  let data;
  if(file){
   const res=await fetch('/history/file?instance='+encodeURIComponent(historyInstance),{method:'POST',
       headers:{'Content-Type':'application/octet-stream','X-Local-Token':token},body:file});
   data=await res.json();
   if(!res.ok||!data.ok)throw new Error(data.message||'历史文件读取失败');
  }else{
   $('historyFile').value='';
   data=await post('/history/scan',{instance:historyInstance});
  }
  historyCandidates=data.options||[];
  for(const [i,opt] of historyCandidates.entries()){
   const entry=make('option',(i+1)+' · '+shown(opt.batch)+' · '+shown(opt.original)+' · '+armText(opt.arms));
   entry.value=String(i);$('historyChoice').append(entry);
  }
  const n=historyCandidates.length;
  put('historyChoiceLabel','选择历史记录 · '+n+' 条');
  $('historyCandidates').hidden=!n;historyPreview();
  const issues=(data.issues||[]).join('\n');
  put('historyIssues',issues);$('historyIssues').hidden=!issues;
  historyMessage(n?'':'未找到可关联记录。请核对算例文件或选择另一份历史 JSON。');
 }catch(e){historyMessage(e.message||'读取历史失败，请重试。',true)}
 finally{historyLock(false)}
}
function reviewHistoryChange(unlink){
 if(busy)return;
 const r=historyRow(),opt=selectedHistory(),arms=$(unlink?'unlinkArms':'linkArms').value;
 const allowed=unlink?linked(r):availableArms(r,opt);
 if(!arms||![...arms].every(g=>allowed.includes(g))){
  historyMessage('记录已经变化，请关闭并重新打开。',true);return;
 }
 const body={instance:r.instance,arms};
 if(!unlink)body.id=opt.id;
 historyDecision={unlink,body,previous:JSON.stringify(r.history||{})};
 historyMessage();$('historyBrowse').hidden=true;$('historyConfirm').hidden=false;
 put('historyDecision',(unlink?'解除 ':'关联 ')+armText(arms)+' 的历史记录');
 const out=$('historySummary');out.replaceChildren();
 if(unlink){
  for(const g of arms)out.append(historySource(r.history[g],g+' · 当前关联'));
 }else{
  out.append(historySource(opt,armText(arms)+' · 待关联'));
  if(opt.notice)out.append(make('p',opt.notice,'notice'));
 }
 const effects=[];
 if(arms.includes('A'))effects.push(unlink?'移除详情中的 A 参照。':'A 仅在详情中作原 MIP 参照，不计入配对。');
 if(arms.includes('C'))effects.push(unlink?'解除后可在本批重新生成 C，现有 D 保留。':
  '将跳过本批 C 的生成和求解。'+pairHint(opt));
 effects.push('仅更新本批关联，不会修改或删除原记录，也不会自动启动任务。');
 put('historyImpact',effects.join(' '));put('historyApply',unlink?'确认解除':'确认关联');
 $('historyDialog').scrollTop=0;$('historyBack').focus();
}
async function applyHistory(){
 if(busy||!historyDecision)return;
 const {unlink,body,previous}=historyDecision,r=historyRow();
 if(!r||previous!==JSON.stringify(r.history||{})||(!unlink&&body.arms.includes('C')&&r.C)){
  historyMessage('记录已变化，请关闭并重新核对。',true);return;
 }
 historyLock(true);historyMessage('正在更新本批关联…');
 try{
  const data=await post(unlink?'/history/unlink':'/history/link',body);
  await refresh(true);
  errorText=data.message||(unlink?'已解除关联。':'已关联历史记录。');
  isError=false;$('historyDialog').close();note();
 }catch(e){historyMessage(e.message||'未收到操作确认，请刷新后核对。',true)}
 finally{historyLock(false)}
}
$('close').onclick=()=>$('detail').close();
$('detail').addEventListener('close',()=>{view=null;viewRequest++});
for(const tab of ['metrics','models','input','trace'])$(tab).onclick=()=>renderDetail(tab);
$('search').oninput=drawRows;
for(const k of ['tier','filter'])$(k).onchange=drawRows;
for(const sec of ['60','300'])$('s'+sec).onclick=()=>{cut=sec;if(state){metrics();drawRows()}};
if(offline){
 document.body.classList.add('readonly');put('desk','历史记录预览');state=offline.state;draw(true);
}else{
 $('historyScan').onclick=()=>findHistory();
 $('historyFile').onchange=()=>{const file=$('historyFile').files[0];if(file)findHistory(file)};
 $('historyChoice').onchange=historyPreview;
 $('historyLink').onclick=()=>reviewHistoryChange(false);
 $('historyUnlink').onclick=()=>reviewHistoryChange(true);
 $('historyBack').onclick=()=>{
  historyDecision=null;historyMessage();$('historyConfirm').hidden=true;$('historyBrowse').hidden=false;
 };
 $('historyApply').onclick=applyHistory;
 $('closeHistory').onclick=()=>$('historyDialog').close();
 $('historyDialog').addEventListener('cancel',e=>{if(busy)e.preventDefault()});
 $('historyDialog').addEventListener('close',()=>{
  historyInstance=null;historyDecision=null;historyCandidates=[];$('historyFile').value='';
  for(const id of ['historyChoice','historyPreview','historySummary','linkedList','historyIssues'])$(id).replaceChildren();
 });
 function switchScope(next,names=[]){
  if(!state)return;
  scope=next;selected.clear();
  for(const name of names)selected.add(name);
  for(const field of ['search','filter','tier'])$(field).value='';
  $('group').value=next==='fixed'?'D':'CD';
  $('mode').value=next==='fixed'?'pilot':'selected';
  $('list').scrollTop=0;
  draw(true);
 }
 for(const k of ['Fixed','Extra','All'])$('scope'+k).onclick=()=>{
  if(scope!==k.toLowerCase())switchScope(k.toLowerCase());
 };
 $('group').onchange=()=>{configure();drawRows()};
 const parseNames=()=>[...new Set($('addNames').value.split(/[\n\r,，;；\t]+/).map(n=>n.trim()).filter(Boolean))];
 let options=[],scanning=false;
 function enableAdd(){
  for(const key of ['closeAdd','addNames','addFiles','findChoice'])$(key).disabled=busy;
  $('scan').disabled=busy||scanning;
  $('submitAdd').disabled=busy||!(parseNames().length||$('addFiles').files.length);
  put('submitAdd',busy?'校验中…':'校验并添加');
 }
 function addFeedback(msg,issue=false){
  put('addResult',msg);$('addResult').hidden=!msg;$('addResult').classList.toggle('error',issue);
 }
 function listChoices(){
  const text=$('findChoice').value.trim().toLowerCase(),picked=new Set(parseNames());
  const subset=options.filter(c=>c.name.toLowerCase().includes(text));
  $('choices').replaceChildren();
  for(const {name,tier} of subset.slice(0,100)){
   const button=make('button',name+' · '+tier,'minor');
   button.disabled=picked.has(name)||busy;
   button.onclick=()=>{
    if(busy)return;
    $('addNames').value=[...parseNames(),name].join('\n');listChoices();enableAdd();
   };
   $('choices').append(button);
  }
  put('choiceText',subset.length?'点击名称加入上方清单。共 '+subset.length+' 个匹配项。'+(subset.length>100?'仅显示前 100 项，可继续筛选。':''):'没有匹配的未添加文件。');
 }
 let currentImports=[];
 $('openAdd').onclick=()=>{
  currentImports=[];
  $('addNames').value='';$('findChoice').value='';$('addFiles').value='';$('available').hidden=true;
  put('addTag','当前批次 '+state.tag+' · 原有算例和成绩保留，同名项会跳过。');
  addFeedback('');enableAdd();$('addDialog').showModal();
 };
 $('closeAdd').onclick=()=>$('addDialog').close();
 $('addDialog').addEventListener('cancel',e=>{if(busy)e.preventDefault()});
 $('addNames').oninput=()=>{enableAdd();if(!$('available').hidden)listChoices()};
 $('addFiles').onchange=enableAdd;$('findChoice').oninput=listChoices;
 $('scan').onclick=async()=>{
  scanning=true;enableAdd();put('scan','读取中…');
  try{
   const data=await post('/choices',{});options=data.choices;
   $('available').hidden=false;listChoices();
  }catch(e){addFeedback(e.message,true)}
  finally{scanning=false;put('scan','刷新本地算例');enableAdd()}
 };
 $('submitAdd').onclick=async()=>{
  if(busy)return;
  const names=parseNames(),files=[...$('addFiles').files],added=[],issues=[];
  busy=true;configure();enableAdd();
  addFeedback('正在本机校验 MPS 和规范数据，请稍候…');
  function collect(data){added.push(...data.added);issues.push(...data.issues)}
  try{
   if(names.length)collect(await post('/add',{names}));
   for(const [i,file] of files.entries()){
    addFeedback('正在校验文件 '+(i+1)+' / '+files.length+' · '+file.name);
    try{
     const res=await fetch('/upload?name='+encodeURIComponent(file.name),{method:'POST',
      headers:{'Content-Type':'application/octet-stream','X-Local-Token':token},body:file});
     const data=await res.json();
     if(!res.ok||!data.ok)throw new Error(data.message||'文件校验失败');
     collect(data);
    }catch(e){issues.push({name:file.name,reason:e.message})}
   }
  }catch(e){issues.push({name:'导入',reason:e.message})}
  finally{
   await refresh(true);busy=false;
   const msg='已追加 '+added.length+' 例，未添加 '+issues.length+' 例。';
   if(added.length){
    errorText=msg+' 请确认勾选和运行组后再启动。';isError=false;
    currentImports.push(...added);switchScope('extra',currentImports);
   }
   if(!issues.length)$('addDialog').close();
   else{
    addFeedback([msg,...issues.map(x=>x.name+' · '+x.reason)].join('\n'),true);
    $('addNames').value=names.filter(n=>issues.some(x=>x.name===n)).join('\n');
    $('addFiles').value='';$('available').hidden=true;
   }
   enableAdd();configure();
  }
 };

 $('mode').onchange=configure;$('context').onchange=configure;
 $('selectAll').onclick=()=>choose(true);$('toggle').onchange=()=>choose($('toggle').checked);
 $('clear').onclick=()=>{selected.clear();drawRows();configure()};
 $('probe').onclick=()=>{if($('form').reportValidity())action('/probe',api())};
 $('form').onsubmit=event=>{event.preventDefault();if(!$('start').disabled)action('/start',{...api(),group:$('group').value,cohort:scope,mode:$('mode').value,names:[...selected],context:$('context').value})};
 $('stop').onclick=()=>action('/stop',{});
 window.addEventListener('pagehide',()=>{$('key').value=''});
 async function poll(){if(!busy)await refresh();setTimeout(poll,state?.running?2500:6000)}
 poll();
}
