// Local navigation. Hash routes also work with file:// exports.
function landscape() {
  let paths='';
  for(let j=0;j<26;j++){
    const y=j*3.3;
    let d='';
    for(let x=-10;x<251;x+=3){
      const y1=52+y - 19*Math.sin(x/39+j*.105)-42*Math.exp(-((x-164-j*2)**2)/1660)+7*Math.sin(x/20-j*.11);
      d+=(x===-10?'M':'L')+x+' '+y1.toFixed(1);
    }
    paths+=`<path d="${d}"/>`;
  }
  return `<svg class="landscape" viewBox="0 0 240 145" aria-hidden="true"><defs><linearGradient id="slope" x1="0" y1="0.05" x2="0" y2="1"><stop stop-color="currentColor" stop-opacity=".26"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/></linearGradient></defs><g fill="none" stroke="url(#slope)" stroke-width=".92">${paths}</g></svg>`;
}
const hills=landscape();
const narrowScreen=matchMedia('(max-width: 900px)');
narrowScreen.addEventListener('change',()=>{state.mobile=false;chrome();});
function navItem(id){
  let [glyph,text]=tags[id];
  return `<a href="#${id}" data-action="nav" data-value="${id}" title="${text}" ${id===state.view?'aria-current="page"':''}>${icon(glyph,19)}<span>${text}</span></a>`;
}
function chrome(){
  const dark=document.documentElement.dataset.theme==='dark';
  document.body.classList.toggle('compact',state.simple);
  document.body.classList.toggle('menu-open',state.mobile);
  const mode=live?'工作区在线':'离线快照';
  $('#sidebar').innerHTML=`<a class="brand" href="#overview" data-action="nav" data-value="overview">${logo}<strong>AtlasEval</strong></a>
    <nav><div class="section-title">评测中心</div>${['overview','experiments','trials','compare'].map(navItem).join('')}
    <div class="section-title">评测工具</div>${['office','rubric'].map(navItem).join('')}</nav>
    <div class="side-base">${hills}<nav>${navItem('guide')}</nav>
    <button data-action="about" class="connection"><span class="computer">${icon('display',18)}<i></i></span>
    <span><strong>${mode}</strong><small>AtlasEval v${esc(data.version)}</small></span>${icon('right',15)}</button></div>`;
  $('#bar').innerHTML=`<div class="crumbs">${mini('panel','切换导航栏','sidebar',`aria-controls="sidebar" aria-expanded="${narrowScreen.matches?state.mobile:!state.simple}"`)}
  <b></b><span>工作空间</span>${icon('right',14)}<strong>${tags[state.view][1]}</strong></div>
  <div class="quick-actions"><button class="search-box" aria-label="全局搜索" data-action="search">${icon('search',16)}<span>搜索实验、试次…</span><kbd>${/Mac/.test(navigator.platform)?'⌘':'Ctrl'} K</kbd></button>
  ${mini(dark?'sun':'moon',dark?'切换为浅色模式':'切换为深色模式','theme')}
  ${mini('help','使用指南','guide')}<b></b>
  <button class="identity" data-action="about" title="工作区信息" aria-label="工作区信息">AE</button></div>`;
}
function runSummary(r){
  if(r.kind==='office')return `<span>${icon('layers',15)}${names[r.source]}</span><span>${icon('adjust',15)}${esc(r.rubric.revision)}</span><span>${icon('rows',15)}${r.trials.length} 条试次</span>`;
  return `<span>${icon('cpu',15)}${esc(friendly(r.model))}</span><span>${icon('layers',15)}${names[r.source]}</span><span>${icon('date',15)}${showTime(r.time)}</span>`;
}
function heading(){
  const v=state.view,r=selected(),list=v==='experiments',guide=v==='guide';
  const primary=live?action('新建评测','new','plus','primary'):'';
  if(list)return `<div class="page-head"><div><h1>实验记录</h1><p>已载入 ${data.records.length} 组评测</p></div><div class="head-actions">${data.library?action('载入实验','catalog','layers'):''}${primary}</div></div>`;
  if(guide)return '<div class="page-head"><h1>使用指南</h1></div>';
  if(!r)return `<div class="page-head"><div><h1>${tags[v][1]}</h1><p>还没有相应的评测结果</p></div>${primary}</div>`;
  const title=v==='overview'||v==='office'?r.title:tags[v][1];
  return `<div class="page-head"><div class="heading-text">
    <div class="headline"><h1>${v==='overview'||v==='office'?`<button class="title-switch" data-action="switch" title="切换实验">${esc(title)}${icon('down',20)}</button>`:esc(title)}</h1>
    <button class="audit ${state.invalid.has(r.id)?'fail':''}" data-action="audit" title="查看证据摘要">${state.invalid.has(r.id)?icon('alert',14)+'核验异常':icon('shield',14)+'已核验'}</button></div>
    <div class="meta">${v==='overview'||v==='office'?runSummary(r):`<button data-action="switch">${esc(r.title)}${icon('down',15)}</button><span>${names[r.source]}</span>`}</div>
    </div><div class="head-actions">${action(live?'导出':'导出数据','export','download')}${primary}</div></div>`;
}
function draw(keepScroll=false){
  $('#tip').hidden=true;
  chrome();
  const r=selected(),v=state.view;
  let view;
  if(v==='experiments')view=experiments();
  else if(v==='guide')view=guide();
  else if(!r)view=`<section class="card">${empty(inOffice()?'尚未创建业务场景':'尚未载入编程实验',live?'新建离线评测，或从命令行挂载已封存的记录。':'此份快照未包含相关数据。',live?action('新建评测','new','plus','primary'):action('接入说明','guide','guide'))}</section>`;
  else if(v==='overview')view=overview(r);
  else if(v==='trials')view=trials(r);
  else if(v==='compare')view=compare(r);
  else if(v==='office')view=officeView(r);
  else view=rubricView(r);
  const warning=data.warnings?infoBox(`有 ${data.warnings} 个本地记录未能通过核验或缺少父批次，已从视图排除。`,'warn'):'';
  const stale=state.invalid.has(r?.id)&&!['experiments','guide'].includes(v);
  $('#content').innerHTML=heading()+warning+(stale?infoBox('上次核验失败。当前显示的是载入时的数据，修复源文件后请重新核验。','warn'):'')+view;
  if(v==='rubric'&&r)editQuality(r);
  document.title=tags[v][1]+' · AtlasEval';
  if(!keepScroll)window.scrollTo(0,0);
  initPlot();
}
function navigate(view,{preserve=false,replace=false}={}){
  if(!Object.hasOwn(tags,view))view='overview';
  state.mobile=false;closeDialog();
  state.view=view;
  if(view==='trials'&&!preserve)resetTrials();
  if(view==='office'&&!preserve)resetOffice();
  const r=selected();
  const hash='#'+view+(!['experiments','guide'].includes(view)&&r?'/'+encodeURIComponent(r.id):'');
  if(location.hash!==hash){
    try{history[replace?'replaceState':'pushState'](null,'',hash);}catch{location.hash=hash;}
  }
  draw();
}
function route(){
  const [page,id]=location.hash.slice(1).split('/');
  const r=find(id);
  if(r)activate(r);
  const v=Object.hasOwn(tags,page)?page:current()?'overview':book()?'office':'experiments';
  navigate(v,{replace:true});
}
function goTrialFilters(filters){
  resetTrials();Object.assign(state,filters);
  navigate('trials',{preserve:true});
}
function filterAt(slice){goTrialFilters({slice});}
function updatePlot(){
  $('.plot').outerHTML=trends(current());
  $('#tip').hidden=true;
  initPlot();
}
function chooseRun(id,view=null){
  const r=find(id);if(!r)return;
  activate(r);
  navigate(view||(r.kind==='native'?'overview':'office'));
}
function listModal(){
  const r=selected();
  showDialog('切换实验',`<div class="record-options">${byKind(r.kind).map(t=>`<button data-action="select-run" data-value="${t.id}">
    ${icon(t.kind==='native'?'flask':'layers',20)}<div><strong>${esc(t.title)}</strong><small>${names[t.source]} · ${t.trials.length} 条 · ${t.time?showTime(t.time):t.digest.slice(0,10)}</small></div>${r.id===t.id?icon('check'):''}</button>`).join('')}</div>`,
    {footer:link('全部实验记录','experiments')});
}

function about(){
  const text=live?'只在本地执行离线评测。历史数据由启动时指定的目录载入，页面不连接模型服务。':'这份快照可离线搜索、筛选和预览权重。新建评测、核验源文件与保存复评需要运行本地服务。';
  showDialog('AtlasEval Studio',`<div class="intro">${logo}<div><h3>${live?'工作区在线':'离线快照'}</h3><p>版本 ${esc(data.version)}</p></div></div>
    ${fields([['编程与通用实验',byKind('native').length+' 组'],['业务场景',byKind('office').length+' 组']])}${infoBox(text)}`,
    {footer:link('查看使用指南','guide')});
}
function audit(){
  const r=selected();
  const items=[['来源',names[r.source]],['记录数',num(r.trials.length)],['版本',esc(r.version||r.rubric?.revision)],['时间',showTime(r.time)]];
  showDialog('证据核验',`${fields(items)}
    ${state.invalid.has(r.id)?infoBox('源文件核验失败，当前为载入时的数据。','warn'):infoBox(live?'载入时已核验原始证据。可再次检查磁盘上的封存文件及摘要。':'数据在导出前已核验。离线快照无法重新读取原始证据。')}
    ${evidenceBlock(r.digest)}
    <p class="note">完整性校验可发现封存内容变动，不能证明数据来源或模型身份。</p>`,
    {footer:live?action('重新核验','verify','shield','primary'):action('知道了','close','check','primary')});
}
function guide(){
  const help=[
    ['flask','新建评测','本地服务支持编程校准、报销场景矩阵和单次客户端回放。每次新建独立目录，全部使用离线服务。可用命令行载入已经封存的 Agent 评测。'],
    ['bars','读取指标','整体通过率为通过数除以全部试次，包含未知。Agent 表按完整配对问题等权平均 pass@1。缺少必要观测的问题不进入配对统计。费用来自执行估算，不含另行开展的评审。'],
    ['rows','定位失败','选择失败类型筛选试次，点击试次编号查看检查项和事件。失败原因来自可观察证据，不代表已经确认根因。'],
    ['layers','业务场景','主流程涵盖正常批准、澄清、拒绝、取消、重复请求和回执未落库。执行两种路线和两种协议，另有 16 条反例。不同路线、协议或重复执行不增加独立题数。'],
    ['adjust','调整质量分','说明具体性、证据引用和后续指引分为 0 至 2 级。等级乘权重之和除以 2 得到质量分。缺证时留空。保存复评会核对原始摘要并重建硬判定。'],
    ['shield','证据和导出','只挂载可信的本地目录。HTML 包含工作区中所有已载入实验的指标、名称和判据。只分享一份结果时可导出该实验的 JSON 或筛选后的 CSV。']
  ];
  const cmd='atlaseval studio --source /path/to/sealed-run --source /path/to/office-base';
  return `<section class="card guide-start"><div class="intro">${logo}<div><h2>AtlasEval Studio</h2>
    <p>${live?'本地评测工作区':'离线阅读与评分预览'} · v${esc(data.version)}</p></div></div>
    <p>在已安装 AtlasEval 的环境中执行 <code>atlaseval studio</code>，浏览器访问终端中显示的地址。用 <code>--source</code> 载入已有实验，将下方路径替换成封存目录。</p>
    <div class="command"><code>${esc(cmd)}</code>${mini('copy','复制命令','copy',`data-value="${cmd}"`)}</div>
    <p>用 <code>--library runs</code> 指定可供选择的目录，在“实验记录”里点“载入实验”。增加 <code>--export result.html</code> 可生成独立页面。按 <kbd>Ctrl K</kbd> 或 <kbd>⌘ K</kbd> 搜索记录，按 <kbd>Esc</kbd> 关闭弹窗。</p></section>
    <div class="guide-list">${help.map(([glyph,title,text])=>`<article class="card"><h3>${icon(glyph,18)}${title}</h3><p>${text}</p></article>`).join('')}</div>`;
}
function searchDialog(){
  showDialog('搜索工作区',`${searchInput('global','实验、Agent、任务、试次编号')}<div id="hits" class="record-options"></div>`,{cls:'search-dialog'});
  $('#global').focus();showHits('');
}
function showHits(query){
  const needle=query.trim().toLowerCase(),hits=[];
  for(const r of data.records){
    if([r.title,r.name,r.model,r.id,...(r.agents||[]).map(a=>a.label)].join(' ').toLowerCase().includes(needle))
      hits.push([r,null,r.title,names[r.source]+' · '+r.trials.length+' 条记录']);
  }
  if(needle)for(const r of data.records){
    for(const t of r.trials){
      const native=r.kind==='native';
      const key=native?trialString(t,r):[t.id,t.case,t.probe,t.adapter,caseName(t),labels[t.end_to_end]].join(' ').toLowerCase();
      if(key.includes(needle))hits.push([r,t.id,t.id+' · '+(native?agentByID(r,t.agent).label+' · '+t.task:caseName(t)),r.title+' · '+labels[t.state||t.end_to_end]]);
      if(hits.length>=60)break;
    }
    if(hits.length>=60)break;
  }
  $('#hits').innerHTML=hits.slice(0,60).map(([r,id,title,explain])=>`<button data-action="hit" data-value="${r.id}" data-trial="${esc(id)}">${icon(id?'rows':r.kind==='office'?'layers':'flask')}<div><strong>${esc(title)}</strong><small>${esc(explain)}</small></div>${icon('right',15)}</button>`).join('')||empty('未找到匹配结果','试试其他名称或编号。');
}
function exportMenu(){
  const r=selected();
  const choices=[['csv','rows','导出试次 CSV','保留当前页面的筛选条件'],['json','file','导出实验 JSON','当前实验的指标与证据摘要']];
  if(state.view==='rubric'){
    if(!validWeights())choices.shift();
    else choices[0]=['csv','rows','导出评分对照 CSV','保留原分、当前量表分数与筛选条件'];
  }
  if(live)choices.push(['snapshot','download','下载离线工作台','包括工作区中全部 '+data.records.length+' 组记录']);
  showDialog('导出数据',`<div class="record-options">${choices.map(([act,glyph,title,sub])=>`<button data-action="${act}">${icon(glyph,20)}<div><strong>${title}</strong><small>${sub}</small></div>${icon('right',16)}</button>`).join('')}</div>`,{sub:r.title});
}
function exportCsv(){
  const r=selected(),native=r.kind==='native';
  const review=state.view==='rubric'?qualityRows(r):null;
  const rows=review?review.display.map(p=>p.t):state.view==='trials'?shownTrials(r):state.view==='office'?officeRows(r):r.trials;
  const columns=native?['id','agent','task','repeat','state','functional','execution','reason','ms','tokens','cost','currency','digest']:['id','case','probe','route','adapter','original',...axes,'post_attempts','write_count','score','revision','digest'];
  if(review)columns.push('review_score','review_revision','review_status');
  const items=rows.map((t,i)=>{
    const obj={...t,score:t.quality?.score,revision:r.rubric?.revision,currency:r.currency};
    if(review){
      obj.review_score=review.display[i].after;
      obj.review_revision=review.saved?.rubric.revision||state.revision;
      obj.review_status=review.saved?'saved':'preview';
    }
    return columns.map(k=>obj[k]);
  });
  csv([columns,...items],'AtlasEval-'+r.id);
  closeDialog();notify('已导出 '+rows.length+' 条试次');
}

function catalog(choices){
  const candidates=choices.map(c=>`<button data-action="mount" data-value="${c.key}" ${c.loaded?'disabled':''}>
    ${icon(c.kind==='native'?'flask':'layers')}<div><strong>${esc(c.title)}</strong><small>${c.kind==='native'?'原生实验':'办公场景'} · ${c.loaded?'已载入':'选择并核验'}</small></div>
    ${icon(c.loaded?'check':'right',16)}</button>`).join('');
  showDialog('载入已有实验',`<div class="record-options">${candidates||empty('未找到结果','请在指定目录的直接子目录中存放封存的实验或办公场景。')}</div>`,{sub:'仅列出启动时指定目录中的候选结果。完整核验后加入工作区。'});
}
function launchDialog(kind=inOffice()?'matrix':'suite'){
  const names={suite:'编程校准',matrix:'报销矩阵',replay:'单场景回放'};
  const presets={
    suite:`<fieldset><legend>对照程序</legend>
      <div class="choices">${[['reference','参考实现'],['partial','部分实现'],['noop','空白对照']].map(([id,name])=>`<label><input type="checkbox" name="agents" value="${id}" checked>${name}</label>`).join('')}</div></fieldset>
    <fieldset><legend>评测任务</legend><div class="task-list">${Object.entries(data.tasks).map(([k,v])=>`<label><input type="checkbox" name="tasks" value="${k}" ${k.includes('noise')?'':'checked'}><strong>${k}</strong>${esc(v)}</label>`).join('')}</div></fieldset>
    <label class="control" for="repeats">重复轮数</label><select id="repeats">${options([[1,'1 轮'],[2,'2 轮'],[3,'3 轮']],1)}</select>`,
    matrix:`<div class="task-list matrix-list">${cases.map(k=>`<span>${icon('check',16)}${esc(data.cases[k])}</span>`).join('')}</div>
      ${infoBox('6 个场景 × 2 条路线 × 2 种协议，外加 16 次故障或缺证对照。使用临时 SQLite 台账，另行核对 3 个 A03 回归样例。')}`,
    replay:`<label class="control" for="scenario">业务场景</label>
      <select id="scenario">${options(cases.map(k=>[k,data.cases[k]]),'lost_write')}</select>
      <div class="split-form"><div><label class="control" for="adapter">协议</label><select id="adapter">${options([['jsonrpc','JSON-RPC'],['chat','Chat 工具调用']],'jsonrpc')}</select></div>
      <div><label class="control" for="route">输入来源</label>
        <select id="route">${options([['direct','内置 · 直接查询'],['search','内置 · 检索版本'],['script','自定义 JSONL']],'direct')}</select></div></div>
      <div id="custom-script" hidden>
        <label for="script" class="control">工具请求 · 每行一条</label>
        <input type="file" id="script-file" accept=".jsonl,.ndjson,.txt" aria-label="选择 JSONL 文件">
        <textarea id="script" class="text mono" rows="6" maxlength="65536" placeholder="以 finish 请求结尾。"></textarea>
        <p class="small">仅提交已脱敏的合成参数。原始请求会保留在服务器的本地证据包中。</p>
      </div>
      <label class="toggle spaced"><input id="missing-state" type="checkbox">模拟缺少独立台账快照</label>`
  };
  const body=`<div id="planner" data-kind="${kind}">
    ${segments(Object.entries(names),kind,'plan-kind')}
    <label class="control" for="title">实验名称</label>
    <input type="text" id="title" maxlength="60" value="${names[kind]} · ${data.records.length+1}" required>
    ${presets[kind]}
    <div id="plan-summary"></div></div>`;
  showDialog('新建评测',body,{cls:'launch',sub:'仅运行内置离线程序，不调用模型或外部系统。',footer:action('取消','close')+action('开始评测','launch','play','primary')});
  planPreview();
}
function readPlan(){
  const plan={kind:$('#planner').dataset.kind,title:$('#title').value.trim()};
  if(plan.kind==='suite'){
    for(const name of ['tasks','agents'])plan[name]=$$('input[name="'+name+'"]:checked',modal).map(x=>x.value);
    plan.repeats=Number($('#repeats').value);
  }else if(plan.kind==='replay'){
    plan.case=$('#scenario').value;plan.adapter=$('#adapter').value;plan.no_state=$('#missing-state').checked;
    const route=$('#route').value;
    if(route==='script')plan.script=$('#script').value.trim();
    else plan.route=route;
  }
  return plan;
}
function planPreview(){
  const p=readPlan();
  const n=p.kind==='suite'?p.tasks.length*p.agents.length*p.repeats:p.kind==='matrix'?40:1;
  const ok=p.title&&n>0&&p.script!=='';
  $('#plan-summary').innerHTML=ok?`<strong>${n} 条试次</strong> · 无模型费用`:'请填写名称并完成评测配置。';
  $('[data-action="launch"]').disabled=!ok;
}
async function perform(request){
  if(!live||state.busy)return;
  state.busy=true;
  const snapshot=request.kind==='snapshot';
  const message={catalog:'正在读取结果目录',mount:'正在核验所选实验',verify:'正在核验证据',snapshot:'正在核验全部实验与复评记录',regrade:'正在复核原始证据并保存评分'}[request.kind]||'正在执行离线评测';
  const wasForm=modal.open;
  if(!wasForm)showDialog(message,'');
  const busy=document.createElement('div');
  busy.className='busy';busy.setAttribute('role','status');
  busy.innerHTML=`<span class="spinner"></span>${message}…`;modal.append(busy);
  modal.setAttribute('aria-busy','true');
  let res,err;
  try {
    const headers={'X-AtlasEval':data.token};
    const response=snapshot
      ?await fetch('/snapshot.html',{headers})
      :await fetch('/api/action',{method:'POST',headers:{...headers,'Content-Type':'application/json'},body:JSON.stringify(request)});
    res=snapshot&&response.ok?await response.blob():await response.json();
    if(!response.ok){
      err=res.error||'请求未完成。';
      if(request.kind==='verify'&&response.status===422){state.invalid.add(request.parent);draw(true);}
    }
  }catch{err='未收到服务响应，请检查工作区连接并刷新记录。';}
  state.busy=false;modal.removeAttribute('aria-busy');busy.remove();
  if(err){
    if(!wasForm)showDialog('操作未完成',infoBox(esc(err),'warn'));
    else {
      $('.request-error',modal)?.remove();
      $('.dialog-body',modal).insertAdjacentHTML('beforeend',`<p class="request-error bad">${esc(err)}</p>`);
      $('.request-error',modal).scrollIntoView({block:'nearest'});
    }
    return;
  }
  closeDialog();
  if(snapshot){
    state.invalid.clear();draw(true);
    download(res,'text/html;charset=utf-8','AtlasEval-Studio.html');return;
  }
  if(res.candidates){catalog(res.candidates);return;}
  if(res.verified){
    if(state.invalid.delete(res.id))draw(true);
    notify('已核验原始证据与摘要');return;
  }
  const r=res.record;
  data.records=[r,...data.records.filter(x=>x.id!==r.id)];
  if(request.kind==='regrade'){
    loadWeights(r,r.revisions.at(-1).digest);draw(true);notify('复评已保存，原始结果保持不变');
  }else{
    chooseRun(r.id);notify((request.kind==='mount'?'载入完成':'评测完成')+'，已核验 '+r.trials.length+' 条记录');
  }
}

document.addEventListener('click',event=>{
  const btn=event.target.closest('[data-action]');
  if(!btn||state.busy||btn.disabled)return;
  if(btn.tagName==='A')event.preventDefault();
  const {action:act,value:v}=btn.dataset;
  const r=current();
  switch(act){
    case 'skip':$('#content').focus();break;
    case 'sidebar':
      if(narrowScreen.matches)state.mobile=!state.mobile;else state.simple=!state.simple;
      chrome();break;
    case 'nav':navigate(v);break;
    case 'theme':useTheme(document.documentElement.dataset.theme==='dark'?'light':'dark');chrome();break;
    case 'search':searchDialog();break;
    case 'hit':
      chooseRun(v);
      if(btn.dataset.trial){
        if(find(v).kind==='office'){resetOffice();officeDetail(btn.dataset.trial);}
        else trialDetail(btn.dataset.trial);
      }
      break;
    case 'open-record':chooseRun(v);break;
    case 'switch':listModal();break;
    case 'select-run':chooseRun(v,state.view);break;
    case 'close':closeDialog();break;
    case 'audit':audit();break;
    case 'about':about();break;
    case 'copy':copyText(v);break;
    case 'guide':case 'experiments':case 'trials':case 'compare':case 'rubric':navigate(act);break;
    case 'passed':goTrialFilters({verdict:'pass'});break;
    case 'failed':goTrialFilters({verdict:'fail'});break;
    case 'reason':goTrialFilters({verdict:'fail',reason:v});break;
    case 'agent':goTrialFilters({agent:v});break;
    case 'task':goTrialFilters({task:v});break;
    case 'duration':state.metric='time';updatePlot();break;
    case 'metric':state.metric=v;updatePlot();break;
    case 'series':
      if(state.hidden.has(v))state.hidden.delete(v);
      else if(state.hidden.size<r.agents.length-1)state.hidden.add(v);
      else {notify('至少保留一条曲线');break;}
      updatePlot();break;
    case 'table-mode':state.summaryTab=v;draw(true);break;
    case 'sort':
      state.dir=state.sort===v?-state.dir:v==='name'?1:-1;state.sort=v;
      $('.roster .table-scroll').outerHTML=rankTable(r);break;
    case 'swap':state.pair.reverse();draw(true);break;
    case 'trial':trialDetail(v);break;
    case 'reset-trials':resetTrials();draw(true);break;
    case 'next-page':case 'prev-page':
      state.page+=act==='next-page'?1:-1;
      refreshResults();$('.filters').scrollIntoView({block:'nearest'});break;
    case 'flow':state.flow=v;draw(true);break;
    case 'reset-office':resetOffice();draw(true);break;
    case 'office-trial':officeDetail(v);break;
    case 'reset-weight':loadWeights(book(),'base');draw(true);break;
    case 'export':exportMenu();break;
    case 'csv':exportCsv();break;
    case 'json':download(JSON.stringify(selected(),null,2),'application/json','AtlasEval-'+selected().id+'.json');closeDialog();break;
    case 'weight-json':download(JSON.stringify(proposed(),null,2),'application/json','rubric-'+state.revision+'.json');break;
    case 'snapshot':perform({kind:'snapshot'});break;
    case 'new':launchDialog();break;
    case 'catalog':perform({kind:'catalog'});break;
    case 'mount':perform({kind:'mount',key:v});break;
    case 'plan-kind':launchDialog(v);break;
    case 'launch':perform(readPlan());break;
    case 'save-rubric':perform({kind:'regrade',parent:book().id,rubric:proposed()});break;
    case 'verify':perform({kind:'verify',parent:selected().id});break;
  }
});
document.addEventListener('input',e=>{
  const el=e.target;
  if(el.id==='global')showHits(el.value);
  if(['query','experimentQuery'].includes(el.id)){
    state[el.id]=el.value;state.page=1;refreshResults();
  }
  if(el.dataset.weight)weightChange(el);
  if(el.id==='revision'){state.revision=el.value;editQuality(book());}
  if(el.closest('#planner'))planPreview();
});
document.addEventListener('change',async e=>{
  const el=e.target;
  if(el.id==='script-file'&&el.files.length){
    const input=$('#script'),file=el.files[0];
    input.value='';
    try{
      if(file.size>65536)throw new Error();
      const text=new TextDecoder('utf-8',{fatal:true}).decode(await file.arrayBuffer());
      if(!input.isConnected||el.files[0]!==file)return;
      input.value=text;
      $('.request-error',modal)?.remove();
    }catch{
      $('.request-error',modal)?.remove();
      input.insertAdjacentHTML('afterend','<p class="request-error bad">请选择不超过 64 KiB 的 UTF-8 请求文件。</p>');
    }
  }
  if(el.dataset.filter){state[el.dataset.filter]=el.value;state.page=1;refreshResults();}
  if(el.id==='changed'){state.changed=el.checked;editQuality(book());}
  if(el.id==='preset'){
    if(el.value!=='custom')loadWeights(book(),el.value);
    else state.version='custom';
    draw(true);
  }
  if(el.id.startsWith('pair-')){
    const i=Number(el.id.slice(-1));
    if(state.pair[1-i]===el.value)state.pair.reverse();else state.pair[i]=el.value;
    draw(true);
  }
  if(el.id==='route')$('#custom-script').hidden=el.value!=='script';
  if(el.closest('#planner'))planPreview();
});
document.addEventListener('keydown',e=>{
  if(state.busy)return;
  if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){
    e.preventDefault();if(!modal.open)searchDialog();
  }else if(e.key==='Escape'&&state.mobile&&!modal.open){
    state.mobile=false;chrome();
  }else if(e.key==='Enter'&&e.target.id==='global')$('#hits button')?.click();
  else if(modal.open&&modal.classList.contains('drawer')&&['ArrowLeft','ArrowRight'].includes(e.key)){
    $('.neighbors button:'+(e.key==='ArrowLeft'?'first':'last')+'-child')?.click();
  }
});
modal.addEventListener('cancel',e=>{if(state.busy)e.preventDefault();});
modal.addEventListener('click',e=>{
  if(e.target!==modal)return;
  const b=modal.getBoundingClientRect();
  if(e.clientX<b.left||e.clientX>b.right||e.clientY<b.top||e.clientY>b.bottom)closeDialog();
});
window.addEventListener('hashchange',route);
window.addEventListener('scroll',()=>{$('#tip').hidden=true;},{passive:true});
route();
