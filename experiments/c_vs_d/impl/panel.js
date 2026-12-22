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
const report=()=>state.paired[cut];
const at=r=>report().rows[r.instance];
const mismatch=r=>Object.values(r.D?.alignment||{}).includes(false);
const selectable=r=>r.ready&&!r.D&&state.active!==r.instance;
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
 for(const id of ['base','model','wire','key','mode','probe'])$(id).disabled=locked;
 $('context').disabled=locked||state?.locked;
 $('stop').disabled=!running||busy||!online||state.stopping;
 put('stop',state?.stopping?'正在等待本例结束':'本例后停止');
 const extended=$('context').value==='extended';
 put('contextHelp',(extended?'增强模式可按偏移或关键词查附件，和矩阵共用每轮 4 次额度。':'先给结构样本和可用资料，每轮最多补查 4 次 MPS 行列。')+(state?.locked?' 取材方式已锁定。':''));
 if(!state)return;
 for(const r of state.rows)if(!selectable(r))selected.delete(r.instance);
 put('picked','已选 '+selected.size);
 $('clear').disabled=!selected.size;
 const mode=$('mode').value;
 const pending=state.rows.filter(selectable);
 const names=mode==='failed'?state.rows.filter(r=>r.ready&&r.D&&!r.D.valid).map(r=>r.instance):
    mode==='selected'?[...selected]:mode==='pilot'?state.pilot.filter(n=>pending.some(r=>r.instance===n)):pending.map(r=>r.instance);
 const verbs={pilot:'开始试跑',selected:'运行所选',all:'运行待办',failed:'重试失败项'};
 put('start',verbs[mode]+' · '+names.length+' 例');
 $('start').disabled=locked||!names.length;
 const tips={pilot:'每档优先选一例。',all:'跳过已返回项，失败项单独重试。',selected:'仅运行勾选的待办，切换筛选保留勾选。',failed:'新建提交并保留旧目录，按最新提交计分。'};
 put('modeHelp',tips[mode]+(names.length&&names.length<=4?' '+names.join('、'):names.length?' 预览与连通测试不会提交算例。':' 当前范围无可运行项。'));
}
function metrics(){
 const {summary:s,strata,aligned}=report(),n=s.planned,finished=n-s.pending-s.not_ready;
 for(const sec of ['60','300'])$('s'+sec).setAttribute('aria-pressed',String(cut===sec));
 $('count').replaceChildren(make('b',s.paired+' / '+n),' 有效配对');
 put('counts','待运行 '+s.pending+' · 缺输入 '+s.not_ready+' · 失败 '+s.failed+' · 冲突 '+s.conflict);
 $('done').style.width=(n?100*s.paired/n:0)+'%';
 $('issues').style.width=(n?100*(s.failed+s.conflict)/n:0)+'%';
 put('stage',offline?'只读预览 · 本页不检查办公机文件。点开算例可查历史 C 模型、变量映射和改写理由。':state.stage);
 const historical=state.rows.filter(r=>at(r).C.proof).length;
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
 put('scope','固定 '+n+' 例 · 历史 C 在 '+cut+' 秒内证毕 '+historical+' 例。'+(offline?'本页尚无 D 成绩。':'只运行 D，已返回 '+finished+' 例。'));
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
 put('time',s.matched_times?'共同证毕可计时 '+s.matched_times+' 例，C 更快 '+s.C_faster+'，D 更快 '+s.D_faster+'，持平 '+s.tie+'。D / C 时间几何均值 '+ratio(s.geomean_D_over_C)+'，大于 1 表示 C 更快。':s.paired?'当前无共同证毕且时间可用的算例，暂不计算时间比。':'D 返回有效结果后才统计配对。未运行、缺输入、失败和冲突都不判输赢。');
 put('hint',s.paired?'双方保可行集 '+s.feasible_set+' · 仅保最优 '+s.optimality_only+' · 存在未改写 '+s.unchanged+' · 类型未定 '+s.unknown:'查看证毕、保最优和未证毕的统计规则');
 const v=s.neither_verified;
 const strataRows=['feasible_set','optimality_only','unchanged','unknown'].map(k=>[label(k),strata[k].paired,strata[k].C_proved,strata[k].D_proved]);
 $('strata').replaceChildren(grid(['分层','配对','C 证毕','D 证毕'],strataRows));
 $('strata').append(make('p','仅 C 证毕中，最优 '+s.C_only_optimal+'，不可行 '+s.C_only_infeasible+'。仅 D 证毕中，最优 '+s.D_only_optimal+'，不可行 '+s.D_only_infeasible+'。'));
 if(aligned)$('strata').append(make('p','另看规范模型、结构摘要指纹与资料数均一致的 '+aligned.paired+' 对，其中 C 证毕 '+aligned.C_proved+'，D 证毕 '+aligned.D_proved+'。'));
 const ranks=[['objective','目标'],['bound','界'],['gap','Gap']].map(([k,name])=>{const q=s['neither_'+k];return [name,q.C,q.D,q.tie,q.unranked]});
 $('open').replaceChildren(grid(['指标','C 优','D 优','持平','缺比较值'],ranks));
 if(v)$('open').append(make('p','有回验解的算例中，双方 '+v.both+'，仅 C '+v.C_only+'，仅 D '+v.D_only+'。双方均无回验解 '+v.neither+'。'));
 const extra=state.rows.filter(mismatch).length;
 put('inputInfo','C 与 D 的任务提示、建模语言限制和求解器不同。主模型、摘要指纹或资料数出现差异 '+extra+' 例。资料数相同不能保证内容完全一致。'+(state.context==='extended'?'本批启用扩展查阅，D 可获取更多附件内容。':''));
 put('foot',offline?'只读历史快照 · 运行、取材预览和新结果导出请使用办公机工作台。':state.check+' · 批次 '+state.tag+' · '+state.root);
}
function visible(){
 const q=$('search').value.trim().toLowerCase(),tier=$('tier').value,f=$('filter').value;
 return state.rows.filter(r=>(!q||(r.instance+' '+r.id).toLowerCase().includes(q))&&(!tier||r.tier===tier)&&
  (!f||at(r).code===f||(codes.includes(at(r).code)&&at(r).stratum===f)||(f==='mismatch'&&mismatch(r))));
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
 if(arm==='D'&&state.active===row.instance){td.append(badge('运行中','dual'));return}
 if(!run){td.append(make('span',offline?'尚未运行':row.ready?'待运行':'未就绪','muted'));return}
 if(!run.valid){td.append(badge('无效','fail'),make('small',label(run.status)));return}
 if(p.proof)td.append(badge(label(p.proof),arm.toLowerCase()),' '+(p.proof_seconds==null?'':seconds(p.proof_seconds)+' s'));
 else{
  td.append(badge(p.objective==null?'未证毕':p.incumbent_status==='verified'?'有回验解':'有报告解'));
  if(p.objective!=null)td.append(make('small','目标 '+p.objective));
 }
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
  tr.insertCell().append(name,make('small',r.id+' · '+r.matrix.n_variables.toLocaleString()+' 变量'));
  tr.insertCell().textContent=r.subtier||r.tier;
  for(const arm of ['C','D'])routeCell(tr.insertCell(),r,arm);
  const verdict=tr.insertCell();
  verdict.append(badge(label(p.code),({conflict:'fail',failed:'fail',C_only:'c',D_only:'d',both:'dual'})[p.code]));
  if(mismatch(r))verdict.append(make('small','输入存在差异','error'));
  else if(codes.includes(p.code))verdict.append(make('small',label(p.stratum)));
  tr.insertCell().textContent=ratio(p.D_over_C);
  tr.insertCell().textContent=shown(r.D?.lookups);
  const op=tr.insertCell(),detail=make('button','详情','plain');detail.onclick=()=>show(r,'metrics');op.append(detail);
  if(!offline&&r.ready){const inspect=make('button','预览','plain');inspect.title='仅解析首轮材料，不请求 API';inspect.disabled=state.running;inspect.onclick=()=>show(r,'input');op.append(inspect)}
  frag.append(tr);
 }
 body.replaceChildren(frag);mark(items);
 put('nrows',items.length+' / '+state.rows.length);
 put('tableInfo',cut+' 秒截点 · 时间比仅用于共同证毕。补查按全部候选累计。筛选只影响表格。');
 $('empty').hidden=items.length>0;
}
function draw(force=false){
 $('live').className='status on';put('live',offline?'只读模式':state.running?'运行中':state.preparing?'处理中':'服务在线');
 if(first){$('base').value=state.base_url||'';$('wire').value=state.wire||'chat';$('model').value=state.model||'';first=false}
 if(state.locked)$('context').value=state.context;
 configure();note();
 const ver=[state.stage,state.active,state.running,state.locked,state.paired['300'].summary.paired,cut].join('|');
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
function alignment(a){
 const keys={main_sha256:'规范模型',summary_sha256:'结构摘要',files:'资料数量'};
 return Object.keys(a||{}).map(k=>keys[k]+(a[k]?'一致':'不同')).join(' · ')||'缺少可核对的历史输入';
}
function rowsDetail(r,out){
 const p=at(r),a=r.A.snapshots.find(x=>Number(x.seconds)===Number(cut))||{};
 const points=[p.C,p.D,{proof:a.proof_status,objective:a.original_objective,bound:a.original_bound,gap:a.relative_gap,incumbent_status:a.incumbent_status}];
 const runs=[r.C,r.D,r.A],data=[];
 const add=(k,fn)=>data.push([k,...runs.map((g,i)=>g?fn(g,points[i],i):null)]);
 add(cut+' 秒内证毕',(g,q)=>g.valid?label(q.proof||'未证毕'):'无效');
 add('原单位目标',(_,q)=>q.objective);add('解的来源',(_,q)=>label(q.incumbent_status));
 add('原单位界',(_,q)=>q.bound);add('相对 Gap',(_,q)=>q.incumbent_status==='verified'?pct(q.gap):'—');
 add('证明时刻 / 秒',(_,q)=>seconds(q.proof_seconds));
 add('最终状态',g=>label(g.status));add('末次总计时 / 秒',g=>seconds(g.seconds));
 add('后端求解 / 秒',g=>seconds(g.solve_seconds));add('展平 / 秒',g=>seconds(g.flatten_seconds));
 add('MPS 导出 / 秒',g=>seconds(g.export_seconds));add('LLM 累计 / 秒',g=>seconds(g.generation_seconds));
 add('原模型回验',g=>label(g.verification));add('Checker 接受',g=>yn(g.checker));
 add('参考值核对',g=>label(g.reference));add('改写声明',g=>label(g.kind));add('源码有变化',g=>yn(g.changed));add('候选次数',g=>g.attempt);
 const reason=p.reason||'';
 out.append(make('p',label(p.code)+' · '+cut+' 秒截点'+(reason?' · '+reason:''),'sub'),
    grid(['指标','C · 改写 CP','D · 改写 MIP','A · 原 MIP（参照）'],data));
 if(p.code==='neither')out.append(make('p','目标、界、Gap 的比较结果依次为 '+[p.objective_winner,p.bound_winner,p.gap_winner].map(x=>x==='tie'?'持平':x?x+' 优':'缺比较值').join('、')+'。','sub'));
 if(r.D?.sampling)out.append(make('p','D 第 '+r.D.submission+' 次提交 · '+alignment(r.D.alignment)+' · 补查 '+r.D.lookups+' 次。','sub'));
 if(r.D?.reason||r.reason)out.append(make('p',[r.D?.reason,r.reason].filter(Boolean).join('\n'),'notice error'));
 out.append(make('p','截点之后的终态和总耗时只用于诊断。C 与 D 的解通过回验，也仍需核对未删去更好解的理由。','muted'));
}
function modelDetail(data,out){
 const duo=make('div',null,'duo');
 for(const arm of ['C','D']){
  const col=make('section'),c=arm==='C',item=c?data.C:data.D?.at(-1),claim=c?item?.claim:item;
  col.append(make('h3',c?'C · 历史 CP 改写':'D · 本次 MIP 改写',arm.toLowerCase()));
  if(!claim)col.append(make('p',c?'没有匹配的历史改写材料。':'暂无改写材料。','muted'));
  else{
   col.append(make('p',label(claim.kind)+' · '+(c?'各轮补查 '+(item.queries||[]).join(' / ')+' 次':'末次候选'),'sub'));
   if(claim.justification)col.append(make('p',claim.justification));
   if(claim.mapping)col.append(block('变量映射',claim.mapping));
   if(item.model)col.append(block('完整 MiniZinc 模型',item.model));
   if(item.reason)col.append(make('p',item.reason,'error'));
  }
  duo.append(col);
 }
 out.append(make('p','先检查原始 x 的投影和目标是否保持，再检查扩展可行性或最优解保留条件。以下为模型的改写声明。','muted'),duo);
}
function traceDetail(data,out){
 if(!data.D?.length){out.append(make('p','当前还没有 D 的调用记录。'));return}
 data.D.forEach((trial,index)=>{
  const stats=trial.interaction||{},usage=stats.usage||{};
  out.append(make('h3','候选 '+(index+1)+' · '+label(trial.status)));
  out.append(make('p','调用 '+shown(stats.calls)+' 次 · HTTP 请求 '+shown(stats.http_attempts)+' 次 · 补查 '+shown(stats.lookups)+' 次 · 输入 / 输出 token '+shown(usage.input_tokens)+' / '+shown(usage.output_tokens),'muted'));
  if(trial.reason)out.append(make('p',trial.reason,'notice error'));
  for(const [j,call] of (trial.calls||[]).entries()){
   const q=stats.queries?.[j],extra=q?' · 查'+label(q.kind)+' · 返回 '+shown(q.result_chars)+' 字符':'';
   if(call.input)out.append(block('第 '+(j+1)+' 次请求'+extra,call.input));
   if(call.output)out.append(block('第 '+(j+1)+' 次回复',call.output));
  }
  out.append(make('p','页面仅展示本次提交，较长内容可能截断。完整记录保留在工作目录。','muted'));
 });
}
async function renderDetail(tab){
 const id=++viewRequest,r=state.rows.find(x=>x.instance===view),out=$('content');
 for(const item of ['metrics','models','input','trace'])$(item).setAttribute('aria-pressed',String(tab===item));
 out.replaceChildren();out.scrollTop=0;
 if(tab==='metrics')return rowsDetail(r,out);
 if(tab==='input'&&!r.ready){out.append(make('p',r.reason||'未找到原始 MPS 文件。'));return}
 if(tab==='input'&&state.running){out.append(make('p','运行中暂不解析新输入，避免干扰求解计时。可在调用记录里查看已完成的请求。'));return}
 out.append(make('p',tab==='input'?'正在本机核对 MPS、DZN 和首轮取材。没有请求模型。':'正在读取本机记录…','sub'));
 try{
  const data=offline?{C:offline.review[r.instance],D:[]}:
   await post(tab==='input'?'/preview':'/detail',{instance:r.instance,context:$('context').value});
  if(id!==viewRequest)return;
  out.replaceChildren();
  if(tab==='models')return modelDetail(data,out);
  if(tab==='trace')return traceDetail(data,out);
  const t=data.task,s=data.sampling,ext=s.context==='extended';
  out.append(make('h3',(ext?'增强取材':'对齐历史 C')+' · 首轮任务约 '+s.task_chars.toLocaleString()+' 字符'),
   make('p',alignment(data.alignment)+'。资料数量相同不代表内容一致。','sub'),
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
$('close').onclick=()=>$('detail').close();
$('detail').addEventListener('close',()=>{view=null;viewRequest++});
for(const tab of ['metrics','models','input','trace'])$(tab).onclick=()=>renderDetail(tab);
$('search').oninput=drawRows;
for(const k of ['tier','filter'])$(k).onchange=drawRows;
for(const sec of ['60','300'])$('s'+sec).onclick=()=>{cut=sec;if(state){metrics();drawRows()}};
if(offline){
 document.body.classList.add('readonly');put('desk','历史记录预览');state=offline.state;draw(true);
}else{
 $('mode').onchange=configure;$('context').onchange=configure;
 $('selectAll').onclick=()=>choose(true);$('toggle').onchange=()=>choose($('toggle').checked);
 $('clear').onclick=()=>{selected.clear();drawRows();configure()};
 $('probe').onclick=()=>{if($('form').reportValidity())action('/probe',api())};
 $('form').onsubmit=event=>{event.preventDefault();if(!$('start').disabled)action('/start',{...api(),group:'D',mode:$('mode').value,names:[...selected],context:$('context').value})};
 $('stop').onclick=()=>action('/stop',{});
 window.addEventListener('pagehide',()=>{$('key').value=''});
 async function poll(){if(!busy)await refresh();setTimeout(poll,state?.running?2500:6000)}
 poll();
}
