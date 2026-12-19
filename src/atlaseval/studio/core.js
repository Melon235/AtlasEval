const $ = (selector, root=document) => root.querySelector(selector);
const $$ = (selector, root=document) => Array.from(root.querySelectorAll(selector));
const data = JSON.parse($('#payload').textContent);
const live = !!data.token;
const esc = v => String(v ?? '').replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const palette = ['#6061ec','#11b39b','#f0a23c','#ee7089','#4087df','#ab70eb','#77af51'];
const color = i => palette[i%palette.length];
const num = (n,places=0) => Number.isFinite(n)?n.toLocaleString('en-US',{maximumFractionDigits:places,minimumFractionDigits:places}):'—';
const pct = (n,p=1) => Number.isFinite(n)?num(n*100,p)+'%':'—';
const cost = (n,currency,p=2) => Number.isFinite(n)?({CNY:'¥',USD:'$'}[currency]||esc(currency)+' ')+num(n,p):'—';
const ms = n => !Number.isFinite(n)?'—':n<1000?num(n)+' ms':num(n/1000,1)+' s';
const count = (rows,key,value) => rows.filter(r=>r[key]===value).length;
const mean = a => a.length && a.every(Number.isFinite) ? a.reduce((x,y)=>x+y,0)/a.length : null;
const sum = a => a.length && a.every(Number.isFinite) ? a.reduce((x,y)=>x+y,0) : null;
const friendly = s => s==='deepseek-flash'?'DeepSeek Flash':s||'本地对照';
const showTime = time => time && Number.isFinite(Date.parse(time))?new Date(time).toISOString().slice(0,16).replace('T',' ')+' UTC':'—';
const byKind = k => data.records.filter(r=>r.kind===k);
const find = id => data.records.find(r=>r.id===id);
const first = k => byKind(k)[0]?.id;
const only = (o,k) => Object.hasOwn(o,k)?o[k]:null;
const names = {live:'历史实测',native:'封存实验',control:'离线对照',replay:'本地回放'};
const labels = {pass:'通过',fail:'失败',unknown:'未知',posted:'已登记',cancelled:'已取消',denied:'权限不足',unconfirmed:'待核实',direct:'直接查询',search:'检索版本',jsonrpc:'JSON-RPC',chat:'Chat',content:'内容',compliance:'合规',business:'业务',handling:'处置',end_to_end:'端到端'};
const causes = {
  passed:'已通过',unknown:'证据不足',plan_read_only_with_write_paths:'只读节点申请写入',
  plan_schema_invalid:'计划结构错误',graph_execution:'执行图异常',gateway_limit:'网关限额',
  write_scope:'写入越界',behavior:'功能未通过',agent_error:'Agent 执行错误',timeout:'执行超时',
  budget_exceeded:'超出预算',agent_limit:'Agent 限额',infrastructure_error:'环境异常',
  before_plan_freeze:'计划生成失败',plan_empty_output:'空计划',plan_json_syntax_error:'计划格式错误',
  plan_duplicate_json_key:'计划字段重复',plan_graph_path_denied:'路径未授权',
  plan_graph_tools_denied:'工具未授权',plan_final_workspace_access_denied:'最终交付越界'
};
const why = k=>only(causes,k)||k;
const taskName = id=>only(data.tasks,id)||id;
const tags = {overview:['grid','评测总览'],experiments:['flask','实验记录'],trials:['rows','试次明细'],compare:['bars','对比分析'],office:['layers','业务场景'],rubric:['adjust','评分量表'],guide:['guide','使用指南']};
const state = {
  view:'overview',native:first('native'),office:first('office'),simple:false,mobile:false,invalid:new Set(),
  metric:'rate',hidden:new Set(),sort:'',dir:1,summaryTab:'agent',query:'',agent:'',task:'',verdict:'',reason:'',round:'',slice:null,page:1,
  experimentQuery:'',experimentType:'',pair:[],case:'',protocol:'',flow:'all',hard:'',situation:'',version:'',weights:null,revision:'',changed:false,busy:false
};
const current = () => find(state.native);
const book = () => find(state.office);
const inOffice = () => ['office','rubric'].includes(state.view);
const selected = () => inOffice()?book():current();
const tbody=(headers,rows,opts='')=>`<div class="table-scroll"><table class="${opts}"><thead><tr>${headers.map(h=>`<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>`;
const cellRow=(cells,params='')=>`<tr ${params}>${cells.map(v=>`<td>${v}</td>`).join('')}</tr>`;
function options(items,value,firstOption=null) {
  return (firstOption!=null?[[ '',firstOption ],...items]:items).map(([k,v])=>`<option value="${esc(k)}" ${String(value)===String(k)?'selected':''}>${esc(v)}</option>`).join('');
}
const chip=(text,tone='muted')=>`<span class="chip ${tone}">${esc(text)}</span>`;
const verdict=(v,effect=false)=>`<span class="pill ${v||'unknown'}"><b></b>${effect?({pass:'已完成',fail:'未完成',unknown:'未知'}[v]||'未知'):(labels[v]||'未记录')}</span>`;
const dot=(c)=>`<i class="dot" style="background:${c}"></i>`;
const link=(text,act,extra='')=>`<button class="link" data-action="${act}" ${extra}>${text}${icon('arrow',15)}</button>`;
const action=(text,act,ico,cl='',extra='')=>`<button class="btn ${cl}" data-action="${act}" ${extra}>${ico?icon(ico,16):''}${esc(text)}</button>`;
const mini=(name,title,act,extra='')=>`<button class="icon-btn" title="${esc(title)}" aria-label="${esc(title)}" data-action="${act}" ${extra}>${icon(name,18)}</button>`;
const legend=(text,tip)=>`<span class="explain" title="${esc(tip)}" aria-label="${esc(tip)}" tabindex="0">${text}${icon('info',15)}</span>`;
const infoBox=(text,tone='')=>`<div class="notice ${tone}">${icon(tone==='warn'?'alert':'info',17)}<span>${text}</span></div>`;
const segments=(choices,value,act)=>`<div class="segments">${choices.map(([k,label])=>`<button data-action="${act}" data-value="${k}" aria-pressed="${value===k}">${label}</button>`).join('')}</div>`;
const empty=(title,explanation,button='')=>`<div class="empty">${icon('layers',29)}<h3>${esc(title)}</h3><p>${esc(explanation)}</p>${button}</div>`;
function useTheme(choice) {
  document.documentElement.dataset.theme=choice;
  try {localStorage.setItem('atlas-theme',choice);} catch {}
}
try {if(localStorage.getItem('atlas-theme')==='dark')useTheme('dark');} catch {}
function resetTrials(){
  Object.assign(state,{agent:'',task:'',verdict:'',reason:'',round:'',slice:null,query:'',page:1});
}
function activate(r){
  if(!r||state[r.kind]===r.id)return;
  state[r.kind]=r.id;
  if(r.kind==='native'){
    resetTrials();
    Object.assign(state,{metric:'rate',hidden:new Set(),sort:'',dir:1,pair:[],summaryTab:'agent'});
  }else{
    Object.assign(state,{case:'',protocol:'',flow:'all',hard:'',situation:'',version:'',weights:null,revision:'',changed:false});
  }
}
const modal=$('#modal');
function closeDialog() {if(modal.open&&!state.busy)modal.close();}
function showDialog(title,body,{cls='',sub='',footer=''}={}){
  modal.className=cls;
  modal.innerHTML=`<div class="dialog-head"><div><h2 id="modal-title">${esc(title)}</h2>${sub?`<p>${esc(sub)}</p>`:''}</div>${mini('close','关闭','close')}</div>
  <div class="dialog-body">${body}</div>${footer?`<div class="dialog-foot">${footer}</div>`:''}`;
  if(!modal.open)modal.showModal();
  $('.dialog-body',modal).scrollTop=0;
  ($('[autofocus]',modal)||$('.icon-btn',modal))?.focus({preventScroll:true});
}
let toastTimer;
function notify(message,error=false){
  const t=$('#toast');
  clearTimeout(toastTimer);
  t.textContent=message;
  t.classList.toggle('error',error);
  t.classList.add('show');
  toastTimer=setTimeout(()=>t.classList.remove('show'),3600);
}
async function copyText(text) {
  try {await navigator.clipboard.writeText(text);notify('已复制');}
  catch {showDialog('复制内容',`<textarea class="text" readonly autofocus>${esc(text)}</textarea>`);$('textarea',modal).select();}
}
function download(content,type,name){
  const url=URL.createObjectURL(new Blob([content],{type}));
  const a=document.createElement('a');a.href=url;a.download=name;document.body.append(a);a.click();a.remove();
  setTimeout(()=>URL.revokeObjectURL(url),2000);
}
function csv(rows,name){
  const clean=v=>{
    let s=String(v??'');
    if(typeof v==='string'&&/^[\s]*[=+@-]/.test(s))s="'"+s;
    return '"'+s.replaceAll('"','""')+'"';
  };
  download('\ufeff'+rows.map(row=>row.map(clean).join(',')).join('\r\n')+'\r\n','text/csv;charset=utf-8',name+'.csv');
}
