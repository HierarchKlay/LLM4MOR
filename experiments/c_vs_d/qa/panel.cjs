/* DOM integration tests. Usage: node qa/panel.cjs <loopback URL> [read-only snapshot] */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const {JSDOM,VirtualConsole}=require('jsdom');
const url=process.argv[2],snapshot=process.argv[3],errors=[];
assert(/^http:\/\/127\.0\.0\.1:\d+$/.test(url));
const virtualConsole=new VirtualConsole();
virtualConsole.on('jsdomError',e=>errors.push(e.message));
const load=html=>new JSDOM(html,{url,runScripts:'dangerously',virtualConsole,beforeParse(w){
 w.AbortSignal=AbortSignal;
 w.fetch=(path,options)=>{assert(path.startsWith('/')&&!path.startsWith('//'));return fetch(url+path,options)};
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
 const dom=load(await (await fetch(url)).text());
 const d=dom.window.document,$=id=>d.getElementById(id);
 try{
  await wait(()=>d.querySelectorAll('#results tr').length===108);
  assert.equal($('context').value,'matched');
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
  d.querySelector('#results .name').click();$('trace').click();
  await wait(()=>$('content').textContent.includes('第 2 次请求'));
  assert(!$('content').textContent.includes(process.env.TEST_key));
  $('close').click();

  // The operator may cancel the dialog, then append ordinary and compressed
  // MPS names from a nested directory. Addition alone must not start a solve.
  const extra=JSON.parse(process.env.TEST_extra);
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
  assert.deepEqual(errors,[]);
 }finally{dom.window.close()}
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
 console.log('PASS · dashboard actions, input preview, model review, API probe, selection, paired status, trace, manual additions and cohort filters');
}
main().catch(e=>{console.error(e);process.exitCode=1});
