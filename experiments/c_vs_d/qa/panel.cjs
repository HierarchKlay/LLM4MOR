/* DOM integration tests. Usage: node qa/panel.cjs <loopback URL> [read-only snapshot] */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {JSDOM,VirtualConsole}=require('jsdom');
const url=process.argv[2],snapshot=process.argv[3],errors=[];
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(url));
const virtualConsole=new VirtualConsole();
virtualConsole.on('jsdomError',e=>errors.push(e.message));
const load=(html,currentC)=>new JSDOM(html,{url,runScripts:'dangerously',virtualConsole,beforeParse(w){
 w.AbortSignal=AbortSignal;
 w.fetch=async(path,options)=>{
  assert(path.startsWith('/')&&!path.startsWith('//'));
  if(path==='/recheck'&&currentC){
   assert.deepEqual(JSON.parse(options.body),{instance:currentC,submission:1});
   return {ok:true,json:async()=>({ok:true,message:'复检请求已核对'})};
  }
  const res=await fetch(url+path,options);
  // Simulate an existing C and a D guard failure without an additional solve.
  const rejection={status:'ERROR',valid:false,can_recheck:true,submission:1,guard_issue:{keyword:'predicate',line:2,column:1},
                   reason:'候选模型第 2 行第 1 列命中禁用词 predicate。'};
  if(path==='/state'&&currentC){
   const state=await res.json();
   state.rows.find(r=>r.instance===currentC).C={status:'ERROR',valid:false};
   state.rows.find(r=>r.instance===currentC).D=rejection;
   state.rows.find(r=>r.extra&&r.instance!==currentC).D={status:'ERROR',valid:false,
       failure_stage:'flat_zinc',flat_primitive:'int_times'};
   return {ok:true,json:async()=>state};
  }
  if(path==='/detail'&&currentC){
   const detail=await res.json();
   detail.D=[{...rejection,model:'% before\npredicate p() = true;\n% <b>after</b>'}];
   return {ok:true,json:async()=>detail};
  }
  return res;
 };
 w.HTMLElement.prototype.scrollIntoView=()=>{};
 w.HTMLDialogElement.prototype.showModal=function(){this.open=true};
 w.HTMLDialogElement.prototype.close=function(){this.open=false;this.dispatchEvent(new w.Event('close'))};
}});
async function wait(fn){
 for(let i=0;i<160;i++){
  assert.deepEqual(errors,[]);
  if(fn())return;
  await new Promise(r=>setTimeout(r,60));
 }
 throw new Error(String(fn));
}
async function main(){
 const html=await (await fetch(url)).text(),dom=load(html);
 const d=dom.window.document,$=id=>d.getElementById(id);
 const extra=JSON.parse(process.env.TEST_extra);
 try{
  await wait(()=>d.querySelectorAll('#results tr').length===108);
  assert.equal($('context').value,'matched');
  assert(!d.querySelector('#results .historyAction'));
  assert(!$('d0'));
  $('s60').click();assert($('tableInfo').textContent.includes('60 秒'));
  $('s300').click();$('filter').value='pending';$('filter').onchange();
  assert.equal($('results').children.length,4);
  $('selectAll').click();assert.equal($('mode').value,'selected');
  assert.equal($('picked').textContent,'已选 4');
  $('clear').click();assert($('start').disabled);
  $('search').value='mock-case-001';$('search').oninput();
  assert.equal($('results').children.length,1);
  d.querySelector('#results .name').click();
  assert($('detail').open&&$('content').textContent.includes('原单位目标'));
  $('models').click();await wait(()=>$('content').textContent.includes('变量映射'));
  $('input').click();await wait(()=>$('content').textContent.includes('规范 MiniZinc 主模型'));
  $('close').click();
  $('context').value='extended';$('context').onchange();
  assert($('contextHelp').textContent.includes('附件'));
  $('context').value='matched';$('context').onchange();
  $('toggle').click();assert($('picked').textContent.includes('1'));
  for(const id of ['base','model','key'])$(id).value=process.env['TEST_'+id];
  $('probe').click();await wait(()=>$('note').textContent.includes('连接测试通过'));
  $('start').click();await wait(()=>$('count').textContent.includes('1 / 108'));
  assert.equal($('key').value,'');assert($('context').disabled);
  $('filter').value='both';$('filter').onchange();assert.equal($('results').children.length,1);
  assert(!$('results').querySelector('.error'));
  d.querySelector('#results .name').click();
  assert($('content').textContent.includes('资料数量一致'));
  assert(!$('content').textContent.includes('可查附件不同'));
  $('trace').click();
  await wait(()=>$('content').textContent.includes('第 2 次请求'));
  assert(!$('content').textContent.includes(process.env.TEST_key));
  $('close').click();

  // The operator may cancel the dialog, then append ordinary and compressed
  // MPS names from a nested directory. Addition alone must not start a solve.
  const names=()=>Array.from(d.querySelectorAll('#results .name'),el=>el.textContent);
  const showsExtras=()=>names().length===extra.length&&extra.every(n=>names().includes(n));
  await wait(()=>!$('openAdd').disabled);
  $('openAdd').click();assert($('addDialog').open);
  $('closeAdd').click();assert(!$('addDialog').open);
  assert.deepEqual(names(),['mock-case-001']);
  $('search').value='';$('search').oninput();$('filter').value='';$('filter').onchange();
  $('openAdd').click();assert($('addDialog').open);
  $('scan').click();
  await wait(()=>!$('available').hidden&&$('choices').children.length===extra.length);
  $('findChoice').value=extra[0];$('findChoice').oninput();
  assert.equal($('choices').children.length,1);
  $('choices').firstElementChild.click();assert.equal($('addNames').value,extra[0]);
  $('addNames').value=extra[0]+', '+extra[1]+'.mps.gz\n'+extra[2]+'.mps';
  $('addNames').dispatchEvent(new dom.window.Event('input',{bubbles:true}));
  assert(!$('submitAdd').disabled);
  $('submitAdd').click();
  await wait(()=>showsExtras()&&(!$('addDialog').open||!$('closeAdd').disabled));
  if($('addDialog').open)$('closeAdd').click();
  assert.equal($('group').value,'CD');assert.equal($('mode').value,'selected');
  assert.equal($('picked').textContent,'已选 '+extra.length);
  assert.equal(d.querySelectorAll('#results input[type=checkbox]:checked').length,extra.length);
  assert($('count').textContent.includes('0 / '+extra.length));
  assert($('modeHelp').textContent.includes('C 3 项，D 3 项'));
  $('group').value='C';$('group').onchange();
  assert($('modeHelp').textContent.includes('C 3 项，D 0 项'));
  $('group').value='CD';$('group').onchange();
  // Opening an extra case must work even though all three records are absent.
  d.querySelector('#results .name').click();
  assert($('detail').open&&$('content').textContent.includes('原单位目标'));
  assert(!$('content').textContent.includes('A · 原 MIP'));
  $('input').click();
  await wait(()=>$('content').textContent.includes('规范 MiniZinc 主模型'));
  $('content').querySelector('.switch button').click();
  await wait(()=>$('content').textContent.includes('C · 标准取材')&&$('content').textContent.includes('CP-SAT'));
  $('close').click();
  $('scopeFixed').click();await wait(()=>names().length===108);
  assert(extra.every(n=>!names().includes(n)));
  assert($('count').textContent.includes('1 / 108'));
  $('scopeAll').click();await wait(()=>names().length===108+extra.length);
  assert(extra.every(n=>names().includes(n))&&names().includes('mock-case-001'));
  $('scopeExtra').click();await wait(showsExtras);
  // A renamed input can reuse records without starting either arm. Keep the
  // filter and the selected D task even as C goes into and out of the queue.
  assert.equal(d.querySelectorAll('#results .historyAction').length,extra.length);
  const historyButton=()=>d.querySelector('#results .historyAction');
  const candidatesReady=()=>!$('historyCandidates').hidden&&!$('historyLink').disabled;
  const confirmHistory=async()=>{
   assert(!$('historyConfirm').hidden);
   assert($('historyImpact').textContent.includes('不会修改或删除原记录'));
   $('historyApply').click();
   await wait(()=>!$('historyDialog').open);
   assert.equal($('search').value,extra[0]);
   assert.equal($('picked').textContent,'已选 1');
   assert(d.querySelector('#results input[type=checkbox]').checked);
  };
  $('search').value=extra[0];$('search').oninput();$('selectAll').click();
  assert($('modeHelp').textContent.includes('C 1 项，D 1 项'));
  historyButton().click();assert($('historyDialog').open);
  $('historyScan').click();await wait(candidatesReady);
  assert.equal($('linkArms').value,'AC');
  for(const text of ['oldname','previous',process.env.TEST_model,'A 仅作参照','C 可关联'])
   assert($('historyPreview').textContent.includes(text));
  for(const text of [process.env.TEST_key,'private-archive.example','/old/home/experiment'])
   assert(!$('historyDialog').textContent.includes(text));
  $('historyLink').click();assert(!$('historyConfirm').hidden);
  assert($('historyImpact').textContent.includes('跳过本批 C'));
  $('historyBack').click();assert($('historyConfirm').hidden);
  assert.equal(historyButton().textContent,'关联历史');
  $('historyLink').click();await confirmHistory();
  assert.equal(historyButton().textContent,'管理历史');
  assert($('modeHelp').textContent.includes('C 0 项，D 1 项'));
  assert($('modeHelp').textContent.includes('只补 D'));
  assert(d.querySelector('#results .linkedMark').textContent.includes('历史 A 参照'));
  d.querySelector('#results .name').click();
  for(const text of ['A · 原 MIP（参照）','C · 历史 CP','oldname','previous','-3'])
   assert($('content').textContent.includes(text));
  $('input').click();await wait(()=>$('content').textContent.includes('规范 MiniZinc 主模型'));
  assert($('content').textContent.includes('仅预览本批 D'));
  assert(!$('content').querySelector('.switch button'));
  $('close').click();
  historyButton().click();assert($('linkedList').textContent.includes('previous'));
  $('unlinkArms').value='C';$('historyUnlink').click();await confirmHistory();
  assert($('modeHelp').textContent.includes('C 1 项，D 1 项'));
  assert.equal(d.querySelector('#results .linkedMark').textContent,'历史 A 参照');
  // Upload from disk instead of scanning. Only C remains available to add.
  historyButton().click();
  const report=JSON.parse(fs.readFileSync(process.env.TEST_history,'utf8'));
  report.llm_model='another-model';
  const perf=report.groups.C.performance;
  perf.checkpoints=perf.checkpoints.filter(p=>p.seconds===300);
  const file=new Blob([JSON.stringify(report)],{type:'application/json'});
  Object.defineProperty($('historyFile'),'files',{configurable:true,value:[file]});
  $('historyFile').dispatchEvent(new dom.window.Event('change'));await wait(candidatesReady);
  assert.equal($('linkArms').value,'C');assert($('linkArms').disabled);
  assert($('historyPreview').textContent.includes('模型标识不同'));
  $('historyLink').click();
  assert($('historySummary').textContent.includes('60 秒'));
  assert($('historyImpact').textContent.includes('不计入配对'));
  await confirmHistory();
  assert($('modeHelp').textContent.includes('C 0 项，D 1 项'));
  $('s60').click();assert($('results').textContent.includes('缺少截点'));
  $('s300').click();assert(!$('results').textContent.includes('缺少截点'));
  historyButton().click();assert.equal($('unlinkArms').value,'AC');
  assert($('linkedList').textContent.includes('模型标识不同'));
  $('historyUnlink').click();await confirmHistory();
  assert.equal(historyButton().textContent,'关联历史');
  assert($('modeHelp').textContent.includes('C 1 项，D 1 项'));
  assert(!d.querySelector('#results .linkedMark'));
  assert.deepEqual(errors,[]);
 }finally{dom.window.close()}
 const guarded=load(html,extra[0]);
 try{
  const $=id=>guarded.window.document.getElementById(id);
  await wait(()=>$('results').children.length===108);
  $('scopeExtra').click();$('search').value=extra[0];$('search').oninput();
  assert($('results').textContent.includes('旧版拦截'));
  assert($('results').textContent.includes('predicate · 可复检'));
  $('filter').value='recheck';$('filter').onchange();
  assert.equal($('results').children.length,1);
  $('results').querySelector('.name').click();
  assert($('content').textContent.includes('第 2 行第 1 列'));
  assert($('content').textContent.includes('不调用 API')&&!$('recheckD').disabled);
  for(const tab of ['trace','models']){
   $(tab).click();
   await wait(()=>$('content').textContent.includes('被拦截的候选模型片段'));
   const code=$('content').querySelector('details[open] pre').textContent;
   assert(code.includes('2  predicate p() = true;')&&code.includes('3  % <b>after</b>'));
  }
  $('metrics').click();$('recheckD').click();
  await wait(()=>$('note').textContent.includes('复检请求已核对'));
  $('search').value='';$('search').oninput();$('filter').value='flat_zinc';$('filter').onchange();
  assert($('results').textContent.includes('无法转为 MIP')&&$('results').textContent.includes('int_times'));
  $('filter').value='recheck';$('filter').onchange();
  $('results').querySelector('.historyAction').click();
  assert($('historyGuard').textContent.includes('不能覆盖'));
  $('historyScan').click();await wait(()=>!$('historyCandidates').hidden);
  assert.equal($('linkArms').value,'A');
  assert.equal($('linkArms').options.length,1);
  $('closeHistory').click();assert(!$('historyDialog').open);
  assert.deepEqual(errors,[]);
 }finally{guarded.window.close()}
 if(snapshot){
  const page=load(fs.readFileSync(snapshot,'utf8')), $=id=>page.window.document.getElementById(id);
  try{
   assert.equal($('results').children.length,108);
   assert(page.window.document.body.classList.contains('readonly'));
   $('results').querySelector('.name').click();$('models').click();
   assert($('content').textContent.includes('完整 MiniZinc 模型'));
   $('close').click();$('tier').value='P4';$('tier').onchange();
   assert($('results').children.length>0&&$('results').children.length<108);
   assert.deepEqual(errors,[]);
  }finally{page.window.close()}
 }
 console.log('PASS · dashboard actions, input preview, model review, API probe, selection, paired status, trace, manual additions, cohort filters and read-only history links');
}
main().catch(e=>{console.error(e);process.exitCode=1});
