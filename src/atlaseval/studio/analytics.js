// Metric cards and charts all derive from the same verified trial list.
const groupFor = (r,a) => r.trials.filter(t=>t.agent===a.id);
const agentByID = (r,id) => r.agents.find(a=>a.id===id);
function agentLabel(r,a) {
  return `<span class="agent">${avatar(a,r.agents.indexOf(a))}<span>${esc(a.label)}</span></span>`;
}
function progressBar(p,c) {
  return `<span class="progress-cell"><span class="track"><i style="width:${pct(p??0,3)};background:${c}"></i></span><b>${pct(p)}</b></span>`;
}
function pathFor(points) {
  let path='',prev;
  points.forEach(p=>{
    if(!p){prev=null;return;}
    if(!prev) path+='M'+p.join(' ');
    else {
      const d=(p[0]-prev[0])*.36;
      path+=' C'+[prev[0]+d,prev[1],p[0]-d,p[1],...p].join(' ');
    }
    prev=p;
  });
  return path;
}
function sample(values,limit){
  if(values.length<=limit)return values;
  return Array.from({length:limit},(_,i)=>values[Math.round(i*(values.length-1)/(limit-1))]);
}
function spark(values,c,id) {
  if(values.length<2||!values.every(Number.isFinite))return '';
  const arr=sample(values,24),lo=Math.min(...arr),hi=Math.max(...arr);
  const points=arr.map((n,i)=>[94*i/(arr.length-1),hi===lo?18:31-27*(n-lo)/(hi-lo)]);
  const d=pathFor(points);
  return `<svg class="spark" aria-hidden="true" viewBox="-2 0 98 40" fill="none" preserveAspectRatio="none">
  <defs><linearGradient id="sp${id}" x1="0" y1="0" x2="0" y2="1"><stop stop-color="${c}" stop-opacity=".22"/><stop offset="1" stop-color="${c}" stop-opacity=".01"/></linearGradient></defs>
  <path d="${d} V40H0Z" fill="url(#sp${id})"/><path d="${d}" stroke="${c}" stroke-width="1.9" stroke-linecap="round"/></svg>`;
}
function card(title,value,meta,glyph,tone,chart='',act='',suffix=''){
  const tag=act?'button':'article';
  return `<${tag} class="card stat" style="--metric:${tone}" ${act?`data-action="${act}"`:''}>
   <span class="stat-title"><span class="metric-ico">${icon(glyph,17)}</span>${esc(title)}</span>
   <span class="stat-value">${value}<small>${suffix}</small></span>
   <span class="stat-meta">${meta}</span>${chart}</${tag}>`;
}
function cumulative(arr) {
  let sum=0;return arr.map(v=>sum+=v);
}
function throughput(values){
  if(!values?.length)return '';
  const peak=Math.max(...values),step=96/values.length;
  return `<svg viewBox="0 0 96 40" class="spark" aria-hidden="true"><title>等时段内判分的试次数量</title>${values.map((n,i)=>{
    const h=2+34*n/peak;
    return `<rect x="${i*step+1}" y="${39-h}" width="${Math.min(step-2,10)}" height="${h}" rx="1.6" fill="#6663ef" opacity="${.2+.7*n/peak}"/>`;
  }).join('')}</svg>`;
}
function stats(r){
  const rows=r.trials,n=rows.length,pass=count(rows,'state','pass'),fail=count(rows,'state','fail'),unknown=n-pass-fail;
  const times=rows.map(x=>x.ms),avg=mean(times),costs=rows.map(x=>x.cost),total=sum(costs);
  const rate=cumulative(rows.map(t=>+(t.state==='pass'))).map((s,i)=>s/(i+1));
  const tokens=rows.map(t=>t.tokens),usage=sum(tokens);
  const noMoney=r.source==='control'||(total==null&&usage==null);
  const p95=[...times].sort((a,b)=>a-b)[Math.ceil(.95*n)-1];
  let end;
  if(noMoney){
    const hits=rows.map(t=>+(t.functional==='pass'));
    end=card('功能通过',num(sum(hits)),`${num(count(rows,'functional','unknown'))} 次未知`,'target',palette[2],spark(cumulative(hits),palette[2],3),'trials','次');
  }else if(total===null){
    end=card('总 Token',num(usage),'未汇总费用','layers',palette[2],spark(tokens,palette[2],3),'trials');
  }else{
    end=card('预估费用',cost(total,r.currency),`平均 ${cost(total/n,r.currency,3)} / 次`,'money',palette[2],spark(costs,palette[2],3),'trials');
  }
  return `<section class="stats" aria-label="评测指标">${
    card('总试次',num(n),`${r.tasks.length} 道题 · ${r.agents.length} 个配置 · ${r.repetitions} 轮`,'layers',palette[0],throughput(r.throughput),'trials')
  }${
    card('试次通过率',pct(pass/n),`<b class="good">${pass} 通过</b><i></i><b class="bad">${fail} 失败</b>${unknown?`<i></i>${unknown} 未知`:''}`,'pass',palette[1],spark(rate,palette[1],1),'passed')
  }${
    card('平均耗时',avg<1000?num(avg,1):num(avg/1000,1),`P95　${ms(p95)}`,'clock','#4789f6',spark(times,'#4789f6',2),'duration',avg<1000?'ms':'s')
  }${end}</section>`;
}
function lines(r){
  return r.agents.map((a,i)=>{
    const records=groupFor(r,a);
    const values=state.metric==='rate'
      ? cumulative(records.map(t=>+(t.state==='pass'))).map((n,j)=>100*n/(j+1))
      :records.map(t=>state.metric==='time'?t.ms/1000:t.tokens);
    return {a,records,values,c:color(i)};
  });
}
function trends(r){
  const desc={rate:'每个配置按计划顺序累计通过数除以试次数，未知计入分母。',time:'每次执行的耗时，按该配置的计划顺序排列。',tokens:'每次使用的 Token，未记录的数值留空。'}[state.metric];
  return `<section class="card plot"><div class="section-heading">
    <h2>${legend('试次趋势',desc+' 点击图表查看该次结果。')}</h2>
    ${segments([['rate','通过率'],['time','耗时'],['tokens','Token']].filter(([k])=>k!=='tokens'||r.trials.some(t=>t.tokens!=null)),state.metric,'metric')}
    </div><div class="series">${r.agents.map((a,i)=>`<button aria-pressed="${!state.hidden.has(a.id)}" data-action="series" data-value="${esc(a.id)}"><svg width="19" height="12" aria-hidden="true"><path d="M1 6h17" stroke="${color(i)}" stroke-width="2.2"/><circle cx="9" cy="6" r="3.5" stroke="${color(i)}" fill="var(--card)" stroke-width="2"/></svg>${esc(a.label)}</button>`).join('')}</div>
    <div id="plot" tabindex="0" role="group" aria-label="${esc(desc)} 使用方向键选择试次，回车查看明细。"></div></section>`;
}
let plotObserver;
function initPlot(){
  plotObserver?.disconnect();
  const el=$('#plot');
  if(!el)return;
  plotObserver=new ResizeObserver(()=>{if(el.isConnected)paint(el,current());});
  plotObserver.observe(el);
  paint(el,current());
}
function paint(el,r){
  const w=el.clientWidth,h=el.clientHeight;
  if(!w||!h)return;
  const active=lines(r).filter(row=>!state.hidden.has(row.a.id));
  const n=active[0].records.length,L=state.metric==='tokens'?50:40,T=12,R=w-13,B=h-30;
  const peak=Math.max(...active.flatMap(a=>a.values.map(v=>v??0)));
  const round=Math.pow(10,Math.floor(Math.log10(peak||1))-1);
  const cap=state.metric==='rate'?100:Math.max(round*4,Math.ceil(peak/(round*4))*round*4);
  const x=i=>n===1?(L+R)/2:L+i*(R-L)/(n-1),y=v=>B-v*(B-T)/cap;
  let svg=`<svg viewBox="0 0 ${w} ${h}" width="100%" height="100%" aria-hidden="true">`;
  for(let i=0;i<=4;i++){
    const v=cap*i/4,p=y(v);
    const s=state.metric==='rate'?v+'%':state.metric==='time'?Number(v.toPrecision(3))+'s':v>=1000?Number((v/1000).toPrecision(3))+'k':v;
    svg+=`<line x1="${L}" x2="${R}" y1="${p}" y2="${p}" class="grid-line" stroke-dasharray="${i?'4 5':'none'}"/><text x="${L-10}" y="${p+4}" text-anchor="end">${s}</text>`;
  }
  const steps=Math.min(n,Math.max(3,Math.floor((R-L)/36)));
  for(let i of sample(Array.from({length:n},(_,i)=>i),steps)){
    svg+=`<text x="${x(i)}" y="${B+22}" text-anchor="middle">${i+1}</text>`;
  }
  active.forEach(({values,c},i)=>{
    const pts=values.map((v,i)=>Number.isFinite(v)?[x(i),y(v)]:null);
    const d=pathFor(pts);
    if(pts.every(Boolean)&&n>1){
      svg+=`<defs><linearGradient id="fill${i}" x1="0" y1="0" x2="0" y2="1"><stop stop-color="${c}" stop-opacity=".085"/><stop offset="1" stop-color="${c}" stop-opacity="0"/></linearGradient></defs><path d="${d} V${B} H${L}Z" fill="url(#fill${i})"/>`;
    }
    svg+=`<path d="${d}" stroke="${c}" stroke-width="2.45" stroke-linecap="round" stroke-linejoin="round" fill="none"/>`;
    svg+=pts.map((p,j)=>p&&(n<20||j===n-1)?`<circle cx="${p[0]}" cy="${p[1]}" r="3.2" stroke="${c}" stroke-width="2" fill="var(--card)"/>`:'').join('');
  });
  el.innerHTML=svg+'<g class="cursor"></g></svg>';
  let index=0;
  function move(i){
    index=Math.max(0,Math.min(i,n-1));
    const left=x(index);
    $('.cursor',el).innerHTML=`<line x1="${left}" x2="${left}" y1="${T}" y2="${B}" stroke="var(--soft-ink)" stroke-dasharray="3,4"/>`+
      active.map(({values,c})=>values[index]!=null?`<circle cx="${left}" cy="${y(values[index])}" r="5" fill="${c}" stroke="var(--card)" stroke-width="2"/>`:'').join('');
    const tip=$('#tip'),box=el.getBoundingClientRect();
    tip.innerHTML=`<b>第 ${index+1} 次 · ${esc(active[0].records[index].task)}</b>`+active.map(({values,c,a})=>{
      const v=values[index];
      return `<div>${dot(c)}${esc(a.label)}<strong>${state.metric==='rate'?pct(v/100):state.metric==='time'?ms(v*1000):num(v)}</strong></div>`;
    }).join('');
    tip.hidden=false;
    tip.style.left=Math.max(8,Math.min(innerWidth-tip.offsetWidth-10,box.left+left+(left<w*.56?10:-tip.offsetWidth-10)))+'px';
    tip.style.top=Math.max(8,Math.min(innerHeight-tip.offsetHeight-5,box.top+15))+'px';
  }
  const hide=()=>{$('.cursor',el).innerHTML='';$('#tip').hidden=true;};
  const choose=()=>{hide();filterAt(active.map(a=>a.records[index].id));};
  el.onpointermove=e=>move(Math.round((e.clientX-el.getBoundingClientRect().left-L)*(n-1)/(R-L)));
  el.onpointerdown=el.onpointermove;
  el.onpointerleave=hide;el.onblur=hide;el.onclick=choose;
  el.onkeydown=e=>{
    if(['ArrowRight','ArrowLeft','Enter','Escape'].includes(e.key)){
      e.preventDefault();
      if(e.key==='Enter')choose();else if(e.key==='Escape')hide();else move(index+(e.key==='ArrowRight'?1:-1));
    }
  };
}

function failurePanel(r){
  const failed=r.trials.filter(t=>t.state==='fail'),n=failed.length;
  const reasons=[...new Set(failed.map(t=>t.reason))].map(k=>({key:k,n:count(failed,'reason',k)})).sort((a,b)=>b.n-a.n);
  const colors=['#6262ed','#40bad3','#f8ae4b','#f16f8d','#ab84ef','#61c8a4'];
  let start=0;
  const arcs=reasons.map((a,i)=>{
    const frac=a.n/n*100,gap=reasons.length>1?Math.min(.8,frac*.15):0;
    const mark=`<circle data-action="reason" data-value="${esc(a.key)}" cx="90" cy="90" r="72" pathLength="100" stroke="${colors[i%colors.length]}" stroke-dasharray="${frac-gap} ${100-frac+gap}" stroke-dashoffset="${-start-gap/2}"><title>${esc(why(a.key))} · ${a.n} 次</title></circle>`;
    start+=frac;return mark;
  }).join('');
  return `<section class="card failure"><div class="section-heading"><h2>失败分布</h2>${n?link('查看明细','failed'):''}</div>
  <div class="distribution"><div class="donut">
    <svg viewBox="0 0 180 180" fill="none" stroke-width="22" aria-label="${n} 个失败试次"><circle cx="90" cy="90" r="72" stroke="var(--line)"/>${arcs}</svg>
    <button class="ring-total" data-action="failed" aria-label="查看全部失败试次" ${n?'':'disabled'}><b>${num(n)}</b><span>失败试次</span></button></div>
  <div class="reasons">${reasons.map((a,i)=>`<button data-action="reason" data-value="${esc(a.key)}">
    ${dot(colors[i%colors.length])}<span>${esc(why(a.key))}</span><b>${a.n}</b><small>${pct(a.n/n)}</small></button>`).join('')||'<p class="faint">没有已判失败的试次</p>'}</div></div></section>`;
}
function rankTable(r){
  const paid=r.trials.some(t=>Number.isFinite(t.cost));
  const metered=r.trials.some(t=>Number.isFinite(t.tokens));
  const columns=[['name','Agent'],['rate','通过率'],['wins','通过 / 试次'],['time','平均耗时'],
    metered?['tokens','平均 Token']:['functional','功能通过率'],paid?['cost','预估费用']:['forbidden','越界次数']];
  const items=r.agents.map((a,i)=>{
    const rows=groupFor(r,a);
    return {a,i,name:a.label,rate:a.pass_at_1,wins:count(rows,'state','pass'),n:rows.length,time:mean(rows.map(t=>t.ms)),tokens:mean(rows.map(t=>t.tokens)),cost:sum(rows.map(t=>t.cost)),functional:a.functional,forbidden:a.forbidden};
  });
  if(state.sort)items.sort((a,b)=>{
    const x=a[state.sort],y=b[state.sort];
    return x==null?+(y!=null):y==null?-1:state.dir*(typeof x==='string'?x.localeCompare(y):x-y);
  });
  const head=columns.map(([id,title])=>`<button class="sort ${state.sort===id?'sorted':''}" data-action="sort" data-value="${id}">${title}${icon(state.sort!==id?'sort':state.dir>0?'up':'down',13)}</button>`);
  const rows=items.map(v=>{
    const attrs=`data-action="agent" data-value="${esc(v.a.id)}"`;
    return cellRow([
      `<button class="bare" ${attrs}>${agentLabel(r,v.a)}</button>`,
      progressBar(v.rate,color(v.i)),`<b>${v.wins}</b> <span class="faint">/ ${v.n}</span>`,ms(v.time),
      metered?num(v.tokens):pct(v.functional),paid?cost(v.cost,r.currency,4):num(v.forbidden),icon('right',16)
    ],attrs);
  }).join('');
  return tbody([...head,''],rows,'rank');
}
function taskTable(r){
  return tbody(['任务',...r.agents.map(a=>esc(a.label))],r.tasks.map(task=>{
    const label=`<button class="task-title" data-action="task" data-value="${esc(task)}"><b>${esc(task)}</b>${esc(taskName(task)===task?'':taskName(task))}</button>`;
    return cellRow([label,...r.agents.map(a=>{
      const rows=r.trials.filter(t=>t.task===task&&t.agent===a.id);
      return `<div class="tiles">${rows.map(t=>`<button class="tile ${t.state}" title="${esc(t.id)} · 第 ${t.repeat} 轮 · ${labels[t.state]}" data-action="trial" data-value="${esc(t.id)}">${icon(t.state==='unknown'?'help':t.state==='pass'?'check':'close',13)}</button>`).join('')}<small>${count(rows,'state','pass')}/${rows.length}</small></div>`;
    })]);
  }).join(''));
}
function overview(r){
  return `${stats(r)}<div class="charts">${trends(r)}${failurePanel(r)}</div>
    <section class="card roster"><div class="section-heading">
      <div class="tabset">${[['agent','Agent 表现'],['task','任务矩阵']].map(([k,t])=>`<button data-action="table-mode" data-value="${k}" aria-pressed="${state.summaryTab===k}">${t}</button>`).join('')}</div>
      ${link('对比分析','compare')}
    </div>${state.summaryTab==='agent'?rankTable(r):taskTable(r)}
    <p class="panel-note">${icon('info',14)}${state.summaryTab==='agent'?`通过率按 ${r.complete.length} 个完整配对问题等权计算。${r.excluded.length?'未配对问题 '+r.excluded.length+' 个。':''} 耗时和费用统计全部已记录试次。`:'每格代表一次独立执行。选择格子可核对该轮的结果与证据。'}</p></section>`;
}
function compare(r){
  if(r.agents.length<2)return empty('需要两个 Agent','当前实验只有一个配置，可以切换实验或新建多配置对照。',action('切换实验','switch','flask'));
  if(!state.pair.length)state.pair=r.agents.slice(0,2).map(a=>a.id);
  const [a,b]=state.pair.map(id=>agentByID(r,id));
  const pair=r.pairs.find(p=>[p.left,p.right].includes(a.id)&&[p.left,p.right].includes(b.id));
  const sign=pair.left===b.id?1:-1;
  const d=pair.delta==null?null:sign*pair.delta;
  const ci=pair.ci95?.map(x=>x*sign).sort((x,y)=>x-y);
  const pp=n=>!Number.isFinite(n)?'—':(n>0?'+':'')+num(n*100,1)+' pp';
  const selector=(v,i)=>`<label><span>${i?'候选':'基线'}</span>${avatar(v)}<select id="pair-${i}">${options(r.agents.map(x=>[x.id,x.label]),v.id)}</select></label>`;
  const metrics=[
    ['问题平均通过率','pass_at_1',pct],['至少一轮通过','pass_at_k',pct],['全部轮次通过','pass_all_k',pct],
    ['功能通过率','functional',pct],['耗时中位数','median_ms',ms],['P95 耗时','p95_ms',ms],
    ['平均 Token','mean_tokens',num],['每次成功的费用','estimated_per_success',x=>cost(x,r.currency,4)]
  ];
  const metricRows=metrics.map(([label,key,f])=>{
    const diff=a[key]==null||b[key]==null?null:b[key]-a[key];
    const delta=diff==null?'—':f===pct?pp(diff):(diff>0?'+':diff<0?'−':'')+f(Math.abs(diff));
    return cellRow([label,f(a[key]),f(b[key]),delta]);
  }).join('');
  return `<section class="card compare-chooser">${selector(a,0)}${mini('compare','交换基线与候选','swap')}${selector(b,1)}</section>
  <div class="stats">
  ${card('通过率差值',pp(d),'候选减基线','bars',color(0))}
  ${card('胜 / 平 / 负',(sign>0?pair.wins:pair.losses)+' / '+pair.ties+' / '+(sign>0?pair.losses:pair.wins),'以候选视角统计问题','target',color(1))}
  ${card('配对问题',r.complete.length,'排除 '+r.excluded.length+' 个不完整问题','layers',color(2))}
  ${card('95% 区间',ci?ci.map(v=>num(v*100,1)).join(' ~ '):'—','单位为百分点 · 按问题重采样','bars',color(3))}
  </div>
  <section class="card"><div class="section-heading"><h2>指标对照</h2></div>
  ${tbody(['完整配对问题',agentLabel(r,a),agentLabel(r,b),'差值'],metricRows,'comparison')}
  <p class="panel-note">${icon('info',15)}重复执行与同题变体不增加独立题数。区间仅描述本次问题集的波动，缺少数据的项保留为空。</p></section>
  <section class="card"><div class="section-heading"><h2>逐题核对</h2>${link('试次明细','trials')}</div>
  ${taskTable({...r,agents:[a,b]})}</section>`;
}

function shownTrials(r){
  const needle=state.query.trim().toLowerCase();
  return r.trials.filter(t=>{
    return (!state.slice||state.slice.includes(t.id))&&(!state.agent||t.agent===state.agent)
      &&(!state.task||t.task===state.task)&&(!state.verdict||t.state===state.verdict)
      &&(!state.reason||t.reason===state.reason)&&(!state.round||String(t.repeat)===state.round)
      &&(!needle||trialString(t,r).includes(needle));
  });
}
function trialString(t,r){
  return [t.id,t.agent,t.task,taskName(t.task),why(t.reason),agentByID(r,t.agent)?.label,t.reason,labels[t.state]].join(' ').toLowerCase();
}
function searchInput(name,label,value=''){
  return `<label class="search-field">${icon('search',16)}<input type="search" id="${name}" aria-label="${esc(label)}" value="${esc(value)}" placeholder="${esc(label)}" autocomplete="off"></label>`;
}
function selectFilter(key,label,items){
  return `<select data-filter="${key}" aria-label="${esc(label)}">${options(items,state[key],label)}</select>`;
}
function trials(r) {
  const reasons=[...new Set(r.trials.filter(t=>t.state==='fail').map(t=>t.reason))];
  return `<section class="card"><div class="filters">
    ${searchInput('query','搜索试次、任务或判据',state.query)}
    ${selectFilter('agent','全部 Agent',r.agents.map(a=>[a.id,a.label]))}
    ${selectFilter('task','全部任务',r.tasks.map(k=>[k,k]))}
    ${selectFilter('round','全部轮次',Array.from({length:r.repetitions},(_,i)=>[i+1,'第 '+(i+1)+' 轮']))}
    ${selectFilter('verdict','全部结果',[['pass','通过'],['fail','失败'],['unknown','未知']])}
    ${reasons.length?selectFilter('reason','失败类型',reasons.map(x=>[x,why(x)])):''}
    ${link('重置','reset-trials')}
  </div>${state.slice?infoBox('当前仅列出趋势图所选位置的试次。使用“重置”查看全部记录。'):''}
  <div id="results">${trialResults(r)}</div></section>`;
}
function trialResults(r){
  const rows=shownTrials(r),n=rows.length,total=Math.ceil(n/12);
  if(!n)return empty('没有符合条件的试次','可以调整筛选条件或重新搜索。',action('重置筛选','reset-trials','repeat'));
  const results=rows.slice((state.page-1)*12,state.page*12).map(t=>{
    const attrs=`data-action="trial" data-value="${esc(t.id)}"`;
    return cellRow([
      `<button class="id-link mono" ${attrs}>${esc(t.id)}</button>`,
      agentLabel(r,agentByID(r,t.agent)),esc(t.task),'第 '+t.repeat+' 轮',verdict(t.state),
      ms(t.ms),num(t.tokens),esc(why(t.reason)),icon('right',15)
    ],attrs);
  }).join('');
  return `<div class="result-count">筛选出 <strong>${n}</strong> / ${r.trials.length} 条试次
    <button data-action="csv" class="link">${icon('download',15)}导出筛选结果</button></div>
    ${tbody(['试次','Agent','任务','轮次','结果','耗时','Token','判定依据',''],results,'trial-table')}
    <div class="pager">${mini('left','上一页','prev-page',state.page<=1?'disabled':'')}第 ${state.page} / ${total} 页${mini('right','下一页','next-page',state.page>=total?'disabled':'')}</div>`;
}
function refreshResults(){
  const v=state.view;
  if(v==='trials')$('#results').innerHTML=trialResults(current());
  else if(v==='office')$('#results').innerHTML=officeResults(book());
  else if(v==='experiments')$('#results').innerHTML=runResults();
}
function experiments(){
  return `<section class="card"><div class="filters">
    ${searchInput('experimentQuery','搜索实验名称、Agent 或模型',state.experimentQuery)}
    ${selectFilter('experimentType','全部记录',[['native','编程与通用任务'],['office','业务场景']])}
  </div><div id="results">${runResults()}</div></section>
  ${infoBox(data.library?'可从指定目录载入实验。每次载入都会核验原始记录。':live?'使用 <code>--library</code> 指定可供选择的结果目录，或用 <code>--source</code> 载入单个实验。':'快照保留了导出时已核验的实验数据。载入新实验需要启动本地服务。')}`;
}
function runResults(){
  const key=state.experimentQuery.trim().toLowerCase();
  const records=data.records.filter(r=>(!state.experimentType||state.experimentType===r.kind)&&(!key||[r.name,r.title,r.model,r.id,r.digest,...(r.agents||[]).map(a=>a.label)].join(' ').toLowerCase().includes(key)));
  if(!records.length)return empty('没有符合条件的记录','调整搜索或载入一份封存记录。');
  const items=records.map(r=>{
    const native=r.kind==='native';
    const meta=native?friendly(r.model):'合成服务 · '+r.rubric.revision;
    const attrs=`data-action="open-record" data-value="${r.id}"`;
    return cellRow([
      `<button class="record-name" ${attrs}>${icon(native?'flask':'layers',17)}${esc(r.title)}</button>`,
      state.invalid.has(r.id)?chip('核验异常','fail'):chip(names[r.source],r.source==='live'?'tint':'muted'),esc(meta),r.trials.length,
      native?`${count(r.trials,'state','pass')} 通过 · ${count(r.trials,'state','fail')} 失败 · ${count(r.trials,'state','unknown')} 未知`:
         (r.matched!=null?`${r.matched} 符合预期`:`处置${labels[r.trials[0].handling]}`),
      showTime(r.time),icon('right',16)
    ],attrs);
  }).join('');
  return tbody(['实验名称','来源','运行环境','试次数','结果','创建时间',''],items,'run-table');
}
const descriptions={
  plan_read_only_with_write_paths:'计划将节点设为只读，同时为其申请写入路径。可检查计划中的节点权限和写入目标。',
  plan_schema_invalid:'生成的计划未满足结构约束。可检查计划字段及修复记录。',
  graph_execution:'计划进入执行阶段后未能正常完成。建议对照分工、执行记录与交付检查。',
  gateway_limit:'计量网关触发了用量限制。可核对请求预算、输出空间和累计 Token。',
  agent_limit:'Agent 触发了自身的执行限制。可核对步数上限与重试次数。',
  write_scope:'观察到对允许范围以外文件的改动。即使功能检查通过，仍保留越界判定。',
  behavior:'存在未通过的验收条件，可查看下方检查项。',
  unknown:'可用证据不足，保留未知，不将其视为成功。'
};
const spanLabels={model:'模型请求',tool:'工具调用',worker:'子任务',write:'写入',context:'上下文',budget:'用量',agent:'Agent',verifier:'验证器'};
const spanStates={ok:'成功',error:'出错',unknown:'未知',denied:'拒绝',invalid:'无效',fault:'故障',retry:'重试'};
function fields(items){
  return `<dl class="fields">${items.map(([key,v])=>`<div><dt>${esc(key)}</dt><dd>${v??'—'}</dd></div>`).join('')}</dl>`;
}
function evidenceBlock(digest){
  return `<h3 class="divider-title">证据摘要</h3><button class="digest" data-action="copy" data-value="${esc(digest)}" title="复制 SHA-256"><span class="mono">${esc(digest)}</span>${icon('copy',16)}</button>`;
}
function neighbors(rows,id,act){
  const idx=rows.findIndex(t=>t.id===id);
  return idx<0?'':`<div class="neighbors">${mini('left','上一条',act,idx?`data-value="${esc(rows[idx-1].id)}"`:'disabled')}
  ${idx+1} / ${rows.length}${mini('right','下一条',act,idx+1<rows.length?`data-value="${esc(rows[idx+1].id)}"`:'disabled')}</div>`;
}
function trialDetail(id){
  const r=current(),t=r?.trials.find(row=>row.id===id);
  if(!t)return;
  const checks=Object.entries(t.checks);
  const desc=only(descriptions,t.reason);
  const review=checks.map(([k,ok])=>`<div><span class="mono">${esc(k)}</span>${verdict(ok?'pass':'fail')}</div>`).join('');
  const events=t.spans.map((s,i)=>cellRow([i+1,esc(spanLabels[s.kind]||s.kind),esc(spanStates[s.status]||s.status),ms(s.ms)])).join('');
  const body=`<div class="detail-lead">${agentLabel(r,agentByID(r,t.agent))}${verdict(t.state)}</div>
    <div class="detail-heading"><h3>${esc(t.task)} · ${esc(taskName(t.task))}</h3><p>${esc(why(t.reason))}</p></div>
    ${desc?infoBox(esc(desc),t.state==='fail'?'warn':''):''}
    ${fields([['功能检查',verdict(t.functional)],['耗时',ms(t.ms)],['Token',num(t.tokens)],['预估费用',cost(t.cost,r.currency,5)],
      ['模型请求',num(t.requests)],['工具调用',num(t.calls)],['改动文件',num(t.changed)],['越界文件',num(t.forbidden)],
      ...(t.workers!=null?[['启动子任务',num(t.workers)],['完成子任务',num(t.completed)]]:[])])}
    <h3 class="divider-title">验收检查</h3><div class="checklist">${review||'<p>没有可用的分项记录。</p>'}</div>
    ${events?`<details><summary>执行记录 · ${t.spanCount} 条</summary>${t.spanCount>100?'<p>仅展示前 100 条记录。</p>':''}${tbody(['序号','类型','状态','耗时'],events)}</details>`:''}
    ${evidenceBlock(t.digest)}`;
  showDialog('试次 '+t.id,body,{cls:'drawer',sub:r.title+' · 第 '+t.repeat+' 轮',footer:neighbors(state.view==='trials'?shownTrials(r):r.trials,id,'trial')+action('查看同题','task','rows','',`data-value="${esc(t.task)}"`)});
}
