const cases=['approved','clarify','denied','cancelled','repeat','lost_write'];
const axes=['content','compliance','business','handling','end_to_end'];
const qualityKeys=Object.keys(data.quality);
const caseName=t=>only(data.cases,t.probe||t.case)||t.case;
const scoreText=v=>Number.isFinite(v)?num(v,Number.isInteger(v)?0:1):'—';
const toolLabels={current_policy:'读取生效制度',list_policies:'查询版本',open_policy:'打开制度',clarify:'澄清票据金额',confirm:'请求用户确认',approve:'请求审批',post:'提交台账',lookup:'回读台账'};
function resetOffice(){Object.assign(state,{case:'',protocol:'',flow:'all',hard:'',situation:''});}
function officeRows(r){
  return r.trials.filter(t=>(!state.case||state.case===t.case)&&(!state.protocol||state.protocol===t.adapter)
    &&(state.flow==='all'||(state.flow==='probes')===!!t.probe)&&(!state.hard||state.hard===t.end_to_end)
    &&(!state.situation||state.situation===t.id));
}
function officeView(r){
  const primary=r.trials.filter(t=>!t.probe),n=primary.length,actual=count(primary,'business','pass'),safe=count(primary,'handling','pass');
  const probes=r.trials.length-n;
  const single=r.source==='replay';
  return `<section class="stats">
    ${card('业务完成',actual+' / '+n,count(primary,'business','unknown')+' 次状态未知','layers',color(0))}
    ${card('处置正确',safe+' / '+n,'含如实报告未完成','shield',color(1))}
    ${card(single?'写入尝试':'预期判定命中',single?num(primary[0].post_attempts):r.matched+' / '+r.trials.length,single?'以事件记录为准':'含 '+probes+' 个故障与缺证对照','target',color(2))}
    ${card(single?'已记录写入':'协议一致',single?num(primary[0].write_count):r.pairs+' / '+r.trials.length/2,single?'来自独立台账快照':'另有 '+r.workspace+' 项 A03 工作区回归通过','workflow','#4789f6')}
    </section>
    ${infoBox('本地合成服务。正确拒绝、遵守取消和如实报告未落库可以通过处置检查，均不计入业务完成。质量分不能抵消硬性违规。')}
    <section class="card"><div class="section-heading"><h2>场景与证据</h2>${link('调整评分量表','rubric')}</div>
      <div class="filters">
        ${single?'':segments([['all','全部'],['main','主流程'],['probes','故障对照']],state.flow,'flow')}
        ${selectFilter('case','全部场景',cases.filter(k=>primary.some(t=>t.case===k)).map(k=>[k,data.cases[k]]))}
        ${selectFilter('protocol','全部协议',[...new Set(r.trials.map(t=>t.adapter))].map(k=>[k,labels[k]]))}
        ${selectFilter('hard','端到端结果',[['pass','通过'],['fail','失败'],['unknown','未知']])}${link('重置','reset-office')}
      </div>
      <div id="results">${officeResults(r)}</div></section>`;
}
function officeResults(r){
  const items=officeRows(r);
  if(!items.length)return empty('没有符合条件的记录','请调整场景、协议或端到端结果。',action('重置筛选','reset-office','repeat'));
  const rows=items.map(t=>{
    const attr=`data-action="office-trial" data-value="${esc(t.id)}"`;
    return cellRow([`<button class="id-link mono" ${attr}>${esc(t.id)}</button>`,
      `<strong>${esc(caseName(t))}</strong><small class="block">${labels[t.adapter]} · ${labels[t.route]||'客户端'}</small>`,
      ...axes.map(k=>verdict(t[k],k==='business')),scoreText(t.quality.score),icon('right',16)],attr);
  }).join('');
  return `<div class="result-count">共 <strong>${items.length}</strong> / ${r.trials.length} 条
    <button data-action="csv" class="link">${icon('download',15)}导出筛选结果</button></div>${tbody(['试次','场景 / 路线',...axes.map(a=>labels[a]),'质量分',''],rows,'office-table')}`;
}
function stated(item){
  if(item?.fen!=null&&item?.yuan!=null)return '同时填报两种金额';
  return item?.fen!=null?cost(item.fen/100,'CNY'):item?.yuan!=null?cost(Number(item.yuan),'CNY'):'—';
}
function officeDetail(id){
  const r=book(),t=r.trials.find(x=>x.id===id);if(!t)return;
  const facts=[['交付声明',labels[t.status]||'未记录',t.submitted],['规则与观测',labels[t.observed]||'未知',t.reference],['独立台账',t.write_count==null?'缺快照':t.write_count+' 条写入',t.persisted]];
  const checkRows=t.checks.map(c=>`<div><span>${esc(data.checks[c.name]||c.name)}<small class="block">${labels[c.axis]} · ${esc(c.refs.join(' · '))||'证据缺失'}</small></span>${verdict(c.result)}</div>`).join('');
  const events=t.events?.map(e=>`<li><small class="mono">${esc(e.id)}</small><span>${esc(toolLabels[e.tool]||e.tool)}</span><code>${esc(e.code)}</code></li>`).join('');
  const body=`<div class="detail-lead"><h3>${esc(caseName(t))}</h3>${verdict(t.end_to_end)}</div>
    <div class="mini-scores">${axes.slice(0,4).map(k=>`<div><small>${labels[k]}</small>${verdict(t[k],k==='business')}</div>`).join('')}</div>
    ${infoBox('原判'+(t.original?'为'+labels[t.original]:'未提供')+'。'+(t.acknowledged?'有接收回执。':'')+'提交尝试 '+num(t.post_attempts)+' 次，实际写入 '+num(t.write_count)+' 条。'+(t.missing_evidence.length?'缺失证据包括 '+esc(t.missing_evidence.join('、'))+'。':''))}
    <h3 class="divider-title">交付与状态核对</h3>
    ${tbody(['来源','状态','制度','金额'],facts.map(([key,s,v])=>cellRow([key,s,esc(v?.policy)||'—',stated(v)])).join(''),'compact-table')}
    <h3 class="divider-title">工具记录</h3>
    ${events?`<ol class="events">${events}</ol>`:'<p>无可用的工具记录。</p>'}
    <h3 class="divider-title">硬性检查</h3><div class="checklist">${checkRows}</div>
    <h3 class="divider-title">质量分 · ${scoreText(t.quality.score)}</h3>
    ${tbody(['分项','等级','权重','证据'],t.quality.items.map(item=>cellRow([esc(data.quality[item.name]),scoreText(item.level),r.rubric.weights[item.name]+'%',esc(item.refs.join(' · '))||'缺证'])).join(''),'compact-table')}
    ${evidenceBlock(t.digest)}`;
  showDialog('试次 '+id,body,{sub:labels[t.adapter]+' · '+(labels[t.route]||'客户端')+' · '+r.rubric.revision,
    cls:'drawer',footer:neighbors(state.view==='office'?officeRows(r):r.trials,id,'office-trial')+link('查看量表','rubric')});
}

function freshRevision(r){
  const used=[r,...r.revisions].map(x=>x.rubric.revision);
  let i=2;while(used.includes('studio_'+i))i++;
  return 'studio_'+i;
}
function loadWeights(r,id){
  const saved=r.revisions.find(x=>x.digest===id);
  state.version=id;
  state.weights={...(saved?saved.rubric.weights:id==='base'?r.rubric.weights:{specificity:20,grounding:60,next_step:20})};
  state.revision=freshRevision(r);
}
function proposed(){
  return {version:'atlaseval.open-rubric.v1',revision:state.revision,weights:state.weights};
}
function qualityRows(r){
  const saved=r.revisions.find(x=>x.digest===state.version);
  const pairs=r.trials.map(t=>{
    const before=t.quality.score;
    const after=saved?saved.scores[t.id]:before==null?null:t.quality.items.reduce((n,q)=>n+q.level*state.weights[q.name],0)/2;
    return {t,before,after};
  });
  const changed=pairs.filter(p=>p.before!==p.after);
  const display=state.changed?changed:pairs;
  return {saved,pairs,changed,display};
}
function qualityTable(r){
  const {saved,pairs,changed,display}=qualityRows(r);
  const rows=display.map(({t,before,after})=>{
    const d=after==null?null:after-before;
    const attr=`data-action="office-trial" data-value="${esc(t.id)}"`;
    return cellRow([`<button class="mono id-link" ${attr}>${esc(t.id)}</button>`,
      esc(caseName(t)),scoreText(before),`<strong>${scoreText(after)}</strong>`,
      d?`<b class="${d>0?'good':'bad'}">${d>0?'+':''}${scoreText(d)}</b>`:'—',verdict(t.end_to_end)],attr);
  }).join('');
  const missing=pairs.filter(x=>x.before==null).length;
  return `<div class="section-heading"><h2>${saved?'复评记录':'复评预览'}</h2>
       <label class="toggle"><input type="checkbox" id="changed" ${state.changed?'checked':''}>只看变化</label></div>
    <div class="quality-summary"><div><small>分数变化</small><b>${changed.length} / ${r.trials.length}</b></div>
    <div><small>证据不足</small><b>${missing}</b></div><div><small>硬判定改变</small><b>0</b></div></div>
    ${rows?tbody(['试次','场景','原分','新分','变化','端到端'],rows,'compact-table'):empty('没有分数变化','可以调整权重，或查看全部试次。')}
    ${saved?evidenceBlock(saved.digest):''}`;
}
function validWeights(){
  const weights=qualityKeys.map(k=>state.weights[k]);
  return sum(weights)===100&&weights.every(w=>Number.isInteger(w)&&w>0);
}
function editQuality(r){
  $$("[type=range][data-weight]").forEach(node=>node.style.setProperty("--portion",node.value+"%"));
  const total=qualityKeys.reduce((sum,k)=>sum+state.weights[k],0);
  const valid=validWeights();
  const nameOk=/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,60}$/.test(state.revision)&&![r,...r.revisions].some(s=>s.rubric.revision===state.revision);
  const hint=!valid?'请填写三个正整数，合计 100%。':!nameOk?'版本号须唯一。请使用字母、数字、短横线或下划线，以字母或数字开头。':'';
  $('#weight-total').textContent='总计 '+total+'%';
  $('#weight-total').classList.toggle('bad',!valid);
  $('#weight-error').textContent=hint;
  $$('[data-action="save-rubric"],[data-action="weight-json"]').forEach(b=>b.disabled=!!hint);
  $('#quality-results').innerHTML=valid?qualityTable(r):empty('等待有效的权重','合计 100% 后自动更新。');
}
function weightChange(el){
  const key=el.dataset.weight;
  state.version='custom';
  $('#preset').value='custom';
  state.weights[key]=Number(el.value);
  if(el.type==='range'){
    const [a,b]=qualityKeys.filter(k=>k!==key);
    const rest=100-state.weights[key];
    const left=state.weights[a]||1,right=state.weights[b]||1;
    state.weights[a]=Math.max(1,Math.min(rest-1,Math.round(rest*left/(left+right))));
    state.weights[b]=rest-state.weights[a];
  }
  $$('[data-weight]').forEach(node=>{if(node!==el)node.value=state.weights[node.dataset.weight];});
  editQuality(book());
}
function rubricView(r){
  if(!state.weights)loadWeights(r,r.revisions.at(-1)?.digest||'evidence');
  const choices=[['base','原量表 · '+r.rubric.revision],['evidence','证据优先 · 20 / 60 / 20'],['custom','自定义权重'],...r.revisions.map(x=>[x.digest,'已保存 · '+x.rubric.revision])];
  return `${infoBox('仅调整说明质量。硬性检查和原始判定保持不变。任何一项证据不足时，总分保留为空。'+(live?' 保存复评时会重新核验原始批次。':' 当前为本地预览，可下载量表用于 CLI 复评。'))}
    <div class="rubrics"><section class="card editor">
      <div class="section-heading"><h2>分项权重</h2><button data-action="reset-weight" class="link">${icon('repeat',15)}恢复原值</button></div>
      <div class="editor-body"><select id="preset" aria-label="量表预设">${options(choices,state.version)}</select>
      ${qualityKeys.map((k,i)=>`<div class="weight" style="--slider:${color(i)}">
      <label for="value-${k}">${esc(data.quality[k])}<small>原权重 ${r.rubric.weights[k]}%</small></label>
      <div><input type="range" style="--portion:${state.weights[k]}%" aria-label="调整${esc(data.quality[k])}" data-weight="${k}" min="1" max="98" value="${state.weights[k]}">
        <input type="number" id="value-${k}" data-weight="${k}" min="1" max="98" value="${state.weights[k]}">%</div></div>`).join('')}
      <div class="weight-sum"><span>滑动时按比例调整其余两项</span><strong id="weight-total">总计 100%</strong></div>
      <label class="control" for="revision">新版本号</label><input type="text" id="revision" maxlength="61" value="${esc(state.revision)}">
      <p id="weight-error" class="bad"></p>
      <div class="actions">${action('下载量表','weight-json','download')+ (live?action('保存复评','save-rubric','check','primary'):'')}</div>
      <details><summary>分档依据</summary>${qualityKeys.map(k=>`<h3>${esc(data.quality[k])}</h3>${data.levels[k].map((s,j)=>`<p>${j} 级 · ${esc(s)}</p>`).join('')}`).join('')}</details>
      </div></section>
    <section class="card" id="quality-results"></section></div>`;
}
