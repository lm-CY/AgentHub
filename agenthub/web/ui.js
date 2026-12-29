'use strict';
const $ = id => document.getElementById(id);
const glyph = {
  add:'M12 5v14M5 12h14',
  reload:'M4 11a8 8 0 1 1 2 6M4 4v7h7',
  find:'M17 10a7 7 0 1 1-14 0 7 7 0 0 1 14 0Zm-2 5 6 6',
  copy:'M10 8h9q2 0 2 2v9q0 2-2 2h-9q-2 0-2-2v-9q0-2 2-2ZM15 5V4q0-1-1-1H4Q3 3 3 4v10q0 1 1 1h1',
  close:'M6 6l12 12M6 18 18 6',
  book:'M5 3h15v18H5ZM3 8h4M3 16h4M15 9a2 2 0 1 1-4 0 2 2 0 1 1 4 0Zm-6 7a4 4 0 0 1 8 0',
  pair:'M3 8h17l-4-4m5 12H4l4 4'
};
const labels={active:'已登记',archived:'已暂停',retired:'已注销'};
const tabs=['book','pairs','resources','plugins'];
const capabilityNames={identity:'会话身份',discovery:'发现会话',send:'发信',receive:'收信',steer:'运行中插话',resources:'资源协作',wake:'主动提醒'};
const receiverNames={host:'宿主内运行',managed:'后台托管',none:'无接收器'};
const errors={
  FORBIDDEN:'此管理链接已失效。请从启动通讯录的终端重新打开。', ADMIN_UNAVAILABLE:'管理凭证无效，请检查本机管理目录。',
  NO_GATEWAY:'当前实例未提供网关配置，请在目标会话内自行注册。',
  GATEWAY_UNAVAILABLE:'无法连接实例网关，请检查 AgentHub 后台服务。',
  DRIVER_UNAVAILABLE:'接收器未连接，请检查对应宿主和接入插件。',
  DRIVER_CHANGED:'接收器刚刚重连，请重新读取候选。',
  DISCOVERY_TIMEOUT:'宿主读取候选会话超时，请重新读取，或在目标会话内自行注册。',
  DISCOVERY_UNSUPPORTED:'当前接入端不支持列出会话，请在目标会话内自行注册。',
  DISCOVERY_UNAVAILABLE:'宿主暂时无法提供会话列表，请稍后重新读取。',
  INVALID_DISCOVERY:'候选记录不完整或存在重复身份，已停止添加。请检查接入插件。',
  DISCOVERY_FAILED:'无法读取候选会话，请核对网关及接入端配置。',
  STALE_DIRECTORY:'通讯录已变化。请关闭此窗口，刷新后重新选择。',
  STALE_SELECTION:'候选已过期或原生会话发生变化，请重新读取列表。',
  ALREADY_REGISTERED:'会话已经登记或已注销，请刷新通讯录。', BAD_NAME:'请输入 1 至 80 个可打印字符。',
  BAD_UID:'请选择两个不同且已启用的会话。', CONFIRM_REQUIRED:'请填写完整的通信短地址。',
  RESOURCE_IN_USE:'资源正在使用或仍有预约，请等待交接完成。',
  RESOURCE_EXISTS:'此分组已有同名资源，请更换名称。',
  RESOURCE_NOT_FOUND:'资源已不存在，请刷新看板。',
  RESOURCE_INVALID:'请检查资源名称、绝对路径和各项时限。',
  RESOURCE_STALE:'资源状态已更新。请关闭此窗口，刷新后重新核对。',
  RESOURCE_MEMBER_BUSY:'此成员仍在使用资源或等待核实，请先完成交接。',
  RESOURCE_BAD_MEMBER:'会话已失效，请刷新后重新选择。',
  RESOURCE_NOT_SUSPECT:'该租约已不再需要核实，请刷新后查看。',
  PLUGIN_UNSUPPORTED:'当前插件不支持此操作，请刷新后在「接入插件」查看可用功能。',
  INVALID:'请检查输入内容。',RETIRED:'此地址已注销。', UNAVAILABLE:'本地数据暂时不可用，请稍后重试。'
};
function el(tag,cls,...contents){
  const x=document.createElement(tag);
  if(cls)x.className=cls;
  for(const child of contents)if(child!=null)x.append(child);
  return x;
}
function icon(id){
  const ns='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(ns,'svg'),p=document.createElementNS(ns,'path');
  for(const [k,v] of Object.entries({viewBox:'0 0 24 24',fill:'none',stroke:'currentColor','stroke-width':'1.8','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'}))svg.setAttribute(k,v);
  p.setAttribute('d',glyph[id]);svg.append(p);return svg;
}
function btn(title,cls,fn){
  const b=el('button',cls,title);
  b.type='button';b.onclick=fn;return b;
}
const txt=t=>el('p','',t);
const meta=(key,value)=>el('div','meta',el('small','',key),value);
const field=(key,node)=>el('label','field',key,node);
function option(text,value){return new Option(text,value);}
function input(placeholder,value=''){
  const x=el('input');x.placeholder=placeholder;x.value=value;x.maxLength=80;return x;
}
function shorten(tag,text){
  const node=el(tag,'ellipsis',text);
  node.title=text;node.dir='auto';return node;
}
const ticket=location.hash.slice(1);
history.replaceState(null,'',location.pathname);
if(ticket)sessionStorage.setItem('agenthub',ticket);
const key=ticket||sessionStorage.getItem('agenthub')||'';
async function api(op,data={}){
  const deadline=(op==='discover'||op==='register')?20000:15000;
  const r=await fetch('/api/'+op,{method:'POST',headers:{Authorization:'Bearer '+key,'Content-Type':'application/json'},body:JSON.stringify(data),cache:'no-store',redirect:'error',signal:AbortSignal.timeout(deadline)});
  const packet=await r.json();
  // A running v0.1.1 console may serve updated JS before its Python process
  // is restarted. It only accepts {instance}, which always reads live data.
  if(op==='discover'&&Object.hasOwn(data,'fresh')&&r.status===400&&packet.error==='INVALID')
    return api(op,{instance:data.instance});
  if(!r.ok)throw Error(errors[packet.error]||'操作未完成。请刷新后核对状态。');
  return packet.result;
}
let db=null, tab='book', toastTimer, modalGeneration=0, reading=0;
const dialog=$('dialog');
const inst=id=>db.instances.find(i=>i.id===id);
const member=id=>db.sessions.find(s=>s.uid===id);
const has=(a,b)=>db.grants.some(([x,y])=>x===a&&y===b);
const relation=(a,b)=>has(a,b)?(has(b,a)?'双向互发':'单向发送'):'单向接收';
function say(message){
  $('toast').textContent=message;$('toast').hidden=false;clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>$('toast').hidden=true,2800);
}
function describe(e){return e instanceof TypeError || e.name==='TimeoutError'?'无法连接本机管理服务，请检查进程并刷新。':e.message;}
function err(e,which='problem'){
  $(which).textContent=describe(e);$(which).hidden=false;
}
function resetFilters(){
  $('query').value='';$('status').value='';$('instance').value='';
}
function setDirectory(next){
  db=next;
  $('runtime').disabled=false;
  $('runtime').classList.toggle('partial',db.runtime?.components?.some(c=>['retrying','missing','stopped'].includes(c.state))||false);
  $('demo').hidden=!db.demo;
  const value=$('instance').value;
  $('instance').replaceChildren(option('全部实例',''),...db.instances.map(i=>option(instanceName(i),i.id)));
  if(inst(value))$('instance').value=value;
  $('stamp').textContent='更新于 '+new Date().toLocaleTimeString('zh-CN',{hour12:false});
}
async function refresh(){
  const n=++reading;
  $('reload').disabled=true;
  try{
    const next=await api('directory');
    if(n!==reading)return;
    setDirectory(next);
    $('error').hidden=true;
    render();
  }catch(e){err(e,'error');$('add').disabled=tab!=='plugins';}
  finally{$('reload').disabled=false;}
}
function instanceName(i){
  return i.name+(db.instances.some(other=>other.id!==i.id&&other.name===i.name)?' · '+i.id.slice(-8):'');
}
// A manifest describes support. Live receiver status comes only from the gateway.
function supports(i,key){
  return !i.plugin || i.plugin.capabilities?.[key]===true;
}
function deliveryAvailable(a,b){
  return supports(inst(a.instance),'send')&&supports(inst(b.instance),'receive');
}
function receiverStatus(i){
  if(db.demo)return '演示实例';
  if(i.plugin?.receiver==='none')return '未配置接收器';
  return i.driver_recent?'接收器近期有响应':'未收到近期心跳';
}
function renderPlugins(){
  $('title').textContent='接入插件';
  $('lead').textContent='每个实例独立接入。插件清单声明支持的功能，接收器心跳单独显示。';
  $('add').replaceChildren(icon('reload'),'刷新插件');
  $('add').disabled=false;
  $('add').onclick=()=>{$('add').disabled=true;refresh();};
  const list=$('plugin-list');
  list.replaceChildren();
  for(const i of db.instances){
    const p=i.plugin;
    const count=db.sessions.filter(s=>s.instance===i.id&&s.state==='active').length;
    const pulse=db.demo||p?.receiver==='none'?'retired':i.driver_recent?'active':'archived';
    const card=el('article','panel plugin-card',
      el('div','plugin-cap',el('div','stack',el('h2','',instanceName(i)),
        el('small','',i.prefix+' · '+count+' 个已启用会话')),el('span','badge '+pulse,receiverStatus(i))));
    if(p){
      const receiver=Object.hasOwn(receiverNames,p.receiver)?receiverNames[p.receiver]:'未声明';
      card.append(el('div','plugin-info',el('strong','',p.name),
        el('code','',p.id+' · '+p.version),el('span','dim','接收方式 · '+receiver)));
      const abilities=el('div','plugin-features');
      for(const [key,title] of Object.entries(capabilityNames)){
        const declared=supports(i,key);
        const item=el('span',declared?'enabled':'absent',title);
        item.title=title+' · '+(declared?'已声明支持':'未声明支持');
        item.setAttribute('aria-label',item.title);
        abilities.append(item);
      }
      card.append(abilities);
    }else{
      card.append(txt('此实例未提供插件清单，沿用原有接入方式。'));
    }
    const hint=!supports(i,'discovery')?'不提供候选列表，请在目标会话内登记。':
      i.can_discover?'可在通讯录中按需读取候选会话。':'未连接发现网关，请在目标会话内登记。';
    card.append(el('p','plugin-hint',hint));
    list.append(card);
  }
  if(!db.instances.length)list.append(el('div','panel empty',el('strong','','暂无接入实例'),txt('接入网关和插件后，在此查看各项能力。')));
}
function copy(value){
  const b=btn(value,'address mono',async()=>{
    try{await navigator.clipboard.writeText(value);say('已复制 '+value);}
    catch{const r=document.createRange();r.selectNodeContents(b);const s=getSelection();s.removeAllRanges();s.addRange(r);const t='复制受限，请按 Ctrl+C 复制所选地址。';if(dialog.open)err(Error(t));else say(t);}
  });
  b.title='复制 '+value;b.setAttribute('aria-label',b.title);b.append(icon('copy'));return b;
}
function identity(s,showAddress=false){
  const i=inst(s.instance);
  const face=el('span','avatar '+i.prefix.toLowerCase(),Array.from(s.display)[0]||i.prefix[0]);
  const text=el('span','stack',shorten('strong',s.display),shorten('small',showAddress?s.short:s.workspace||'未标注工作区'));
  return btn(el('span','identity',face,text),'identity',()=>details(s));
}
function tag(s){return el('span','badge '+s.state,labels[s.state]);}
function match(s){
  const q=$('query').value.toLocaleLowerCase().trim();
  return (!$('instance').value||s.instance===$('instance').value)&&
    [s.display,s.uid,s.short,s.workspace,inst(s.instance).name].some(v=>v.toLocaleLowerCase().includes(q));
}
function grouped(){
  const pairs=[];
  for(const [a,b] of db.grants){
    const x=member(a),y=member(b);
    if(!x||!y||x.state==='retired'||y.state==='retired')continue;
    if(has(b,a)&&a>b)continue;
    pairs.push([x,y]);
  }
  return pairs;
}
function viewBook(s){
  const i=inst(s.instance);
  const count=db.grants.filter(([a,b])=>a===s.uid&&member(b)?.state==='active').length;
  return el('div','row',identity(s),
    el('div','instance stack',shorten('span',instanceName(i)),shorten('small',supports(i,'receive')?receiverStatus(i):'不支持收信')),
    el('div','addr',copy(s.short)),
    el('div','auth',s.state!=='active'?'—':count?btn(count+' 个联系人','link',()=>details(s)):el('span','dim','无主动发信权')),
    el('div','state',tag(s)),btn('详情','link last',()=>details(s)));
}
function viewGrant([a,b]){
  const available=a.state==='active'&&b.state==='active';
  const unsupported=!deliveryAvailable(a,b)||has(b.uid,a.uid)&&!deliveryAvailable(b,a);
  return el('div','row grant',identity(a,true),el('div','direction',
      el('div','',has(b.uid,a.uid)?'← 双向 →':'单向 →'),!available?el('small','','已暂停'):unsupported?el('small','','含未支持的投递方向'):null),identity(b,true),
      btn('管理','link last',()=>available?pair(a,b):details(a.state==='active'?b:a)));
}
function render(){
  if(!db)return;
  const book=tab==='book';
  for(const t of tabs){if(t===tab)$(t).setAttribute('aria-current','page');else $(t).removeAttribute('aria-current');}
  const inventory=tab==='resources',plugins=tab==='plugins';
  $('contacts').hidden=inventory||plugins;
  $('plugin-list').hidden=!plugins;
  $('help').hidden=inventory;
  $('resource-help').hidden=$('inventory').hidden=!inventory;
  document.title=(book?'会话通讯录':inventory?'资源看板':plugins?'接入插件':'通信授权')+' · AgentHub';
  if(plugins){renderPlugins();return;}
  if(inventory){resourcePanel.render();return;}
  $('status').hidden=!book;
  $('title').textContent=book?'会话通讯录':'通信授权';
  $('lead').textContent=book?'只显示已登记的会话。添加会话后，需单独授权才能主动发信。':'每个方向单独授权。收到来信后，收件人可凭原信回复一次。';
  $('add').replaceChildren(icon('add'),book?'添加会话':'新建授权');
  $('add').onclick=()=>book?add():pair();
  $('add').disabled=false;
  const group=grouped();
  const state=$('status').value;
  const visible=book?db.sessions.filter(s=>match(s)&&(state?s.state===state:s.state!=='retired')):group.filter(([a,b])=>match(a)||match(b));
  const cols=book?['通信名称 / 工作区','所属实例','通信短地址','可主动联系','登记状态','']:['发件会话','通信方向','收件会话',''];
  $('list').replaceChildren(el('div','row heading'+(book?'':' grant'),...cols.map(c=>el('div','',c))));
  if(visible.length)$('list').append(...visible.map(book?viewBook:viewGrant));
  else{
    const filters=$('query').value||$('instance').value||(book&&state);
    const message=filters?'没有符合条件的记录':book?'还没有登记会话':'还没有通信授权';
    const tip=filters?'试试其他名称，或清除筛选。':book?'请在目标会话中要求它注册，或从已连接实例中手动选择。':'至少需要两个已登记的会话。';
    const cta=filters?btn('清除筛选','secondary',()=>{resetFilters();render();}):book?btn('添加会话','secondary',add):btn('前往通讯录','secondary',()=>$('book').click());
    $('list').append(el('div','empty',icon(book?'book':'pair'),el('div','',el('strong','',message)),txt(tip),cta));
  }
  $('total').textContent='共 '+visible.length+(book?' 个会话':' 组授权');
}
function modal(title,...children){
  modalGeneration++;
  $('caption').textContent=title;$('form').replaceChildren(...children);
  $('actions').replaceChildren();$('problem').hidden=true;
  if(!dialog.open)dialog.showModal();
  dialog.scrollTop=0;
  return modalGeneration;
}
function closeDialog(){modalGeneration++;dialog.close();}
dialog.addEventListener('close',()=>{
  if(!dialog.open){$('form').replaceChildren();$('actions').replaceChildren();$('problem').textContent='';}
});
function actions(text,fn,cls='primary'){
  const apply=btn(text,cls,async()=>{
    $('problem').hidden=true;apply.disabled=true;
    const generation=modalGeneration;
    try{await fn();}
    catch(e){if(generation===modalGeneration)err(e);}
    finally{apply.disabled=false;}
  });
  $('actions').replaceChildren(btn('取消','secondary',closeDialog),apply);
  return apply;
}
async function save(op,args,success){
  const gen=modalGeneration;
  const r=await api(op,args);
  if(gen===modalGeneration){
    closeDialog();resetFilters();
    await refresh();say(typeof success==='function'?success(r):success);
  }else if(!dialog.open)await refresh();
}
function add(){
  const target=el('select');
  target.append(option('选择要读取的实例',''));
  for(const i of db.instances)target.append(option(instanceName(i)+(supports(i,'discovery')?'':' · 会话内登记'),i.id));
  const zone=el('div'),name=input('例如：架构设计');
  const nameField=field('通信名称',name);nameField.hidden=true;
  const gen=modal('添加会话',field('所属实例',target),txt('选定实例后才读取候选。仅登记你确认的会话，不会自动授予通信权限。'),zone,nameField);
  let args=null,seq=0;
  const submit=actions('确认登记',async()=>{
    if(!args||!name.value.trim())throw Error('请选择会话并填写通信名称。');
    await save('register',{...args,name:name.value.trim()},r=>'已登记 '+r.short+'，尚未授权');
  });
  const check=()=>submit.disabled=!args||!name.value.trim();
  name.oninput=check;check();
  const hint=()=>el('div','meta','也可以在目标会话内说「请把当前会话注册到 AgentHub，通信名称用架构设计」。');
  if(!db.instances.length)zone.append(txt('还没有接入实例，请先添加实例并启动网关。'),hint());
  target.onchange=()=>loadCandidates(false);
  async function loadCandidates(fresh){
    const i=inst(target.value),n=++seq;
    args=null;name.value='';nameField.hidden=true;check();zone.replaceChildren();$('problem').hidden=true;
    if(!i)return;
    if(!supports(i,'discovery')){zone.append(txt(errors.DISCOVERY_UNSUPPORTED),hint());return;}
    if(!i.can_discover){zone.append(txt(errors.NO_GATEWAY),hint());return;}
    zone.append(txt('正在读取可登记的会话…'));
    try{
      const r=await api('discover',{instance:i.id,fresh});
      if(gen!==modalGeneration||n!==seq)return;
      zone.replaceChildren();
      if(!r.sessions.length)zone.append(txt('当前列表没有可添加的会话。空白会话可能还没有进入宿主目录。'),hint());
      else{
        const search=input('按工作区、标题或原生 ID 筛选');
        search.removeAttribute('maxlength');
        const list=el('div','candidates');
        search.oninput=()=>{
          args=null;nameField.hidden=true;check();
          const matches=r.sessions.filter(s=>[s.display,s.workspace,s.native].join(' ').toLowerCase().includes(search.value.toLowerCase().trim()));
          list.replaceChildren();
          for(const s of matches){
            const radio=el('input');radio.type='radio';radio.name='candidate';
            radio.onchange=()=>{
              args={instance:i.id,native:s.native,expires:r.expires,ticket:s.ticket};
              nameField.hidden=false;name.value=Array.from(s.display).slice(0,80).join('');check();
            };
            list.append(el('label','candidate',radio,el('div','stack',el('strong','',s.display||'未命名'),el('small','',s.workspace||'未标注工作区'),el('code','',s.native))));
          }
          if(!matches.length)list.append(txt('没有匹配的会话。'));
        };
        zone.append(field('原生会话',search),list);search.oninput();
      }
      if(r.truncated)zone.append(txt('仅展示部分候选。未找到的会话可自行注册。'));
      zone.append(btn('重新读取候选','link',()=>loadCandidates(true)));
    }catch(e){if(gen===modalGeneration&&n===seq){zone.replaceChildren(hint(),btn('重新读取','link',()=>loadCandidates(true)));err(e);}}
  }
}
function details(s){
  const i=inst(s.instance),v=db.version;
  const name=input('通信名称',s.display);
  const facts=el('div','meta',el('small','','通信短地址'),copy(s.short),el('small','','全局 UID'),copy(s.uid),el('small','','原生会话 ID'),el('code','',s.native));
  modal('会话详情',el('div','hstack',el('strong','',instanceName(i)),tag(s)),txt(s.workspace||'未标注工作区'),facts,field('通信名称',name));
  if(s.state==='retired'){name.disabled=true;$('form').append(txt('此身份已注销，地址不可重用。'));return;}
  const update=btn('保存名称','primary',async()=>{
    try{await save('rename',{uid:s.uid,version:v,name:name.value.trim()},'已保存名称，地址与权限不变');}catch(e){err(e);}
  });
  name.oninput=()=>update.disabled=!name.value.trim()||name.value.trim()===s.display;name.oninput();
  const links=grouped().filter(pair=>pair.includes(s));
  if(s.state==='active'){
    $('form').append(el('div','hstack',btn('设置通信授权','link',()=>pair(s))));
    for(const link of links){
      const other=link.find(t=>t!==s);
      $('form').append(el('div','hstack',el('span','dim',other.state==='archived'?'已暂停':relation(s.uid,other.uid)),btn(other.short,'link',()=>pair(s,other)),shorten('span',other.display)));
    }
  }
  $('actions').append(btn('注销','warn',()=>changeState(s,'retired')),btn(s.state==='archived'?'恢复通信':'暂停通信','secondary',()=>changeState(s,s.state==='archived'?'active':'archived')),update);
}
function changeState(s,state){
  const v=db.version;
  const typed=input(s.short);
  const title={active:'恢复通信',archived:'暂停通信',retired:'注销会话'}[state];
  modal(title,identity(s,true),txt(state==='retired'?'注销将永久撤销授权，原生 ID 不能重新登记。原生会话不会删除。断线插件的旧授权最多还可使用 60 秒。':state==='archived'?'暂停该地址的通信，保留登记与授权。断线插件最多可能继续使用 60 秒的旧规则。':'恢复通信后，原有授权重新生效，待投消息可能继续投递。'));
  if(state==='retired')$('form').append(field('输入完整短地址以确认注销',typed));
  const submit=actions('确认'+title,()=>save('state',{version:v,uid:s.uid,state,confirm:typed.value.trim()},'已更新登记状态'),state==='retired'?'danger':'primary');
  if(state==='retired'){typed.oninput=()=>submit.disabled=typed.value.trim()!==s.short;typed.oninput();}
}
function pair(a,b){
  const active=db.sessions.filter(s=>s.state==='active');
  if(active.length<2){modal('通信授权',txt('至少需要两个已登记且未暂停的会话。'));$('actions').append(btn('添加会话','primary',add));return;}
  const select=(key)=>{
    const s=el('select');s.append(option('请选择会话',''));
    for(const x of active)s.append(option(x.display+' · '+x.short,x.uid));
    s.value=key||'';return s;
  };
  const first=select(a?.uid),second=select(b?.uid),choices=el('div'),v=db.version;
  const out=el('input'),inc=el('input');out.type=inc.type='checkbox';
  modal('设置通信授权',field('会话 A',first),field('会话 B',second),choices,txt('勾选表示可主动发信。对方可凭每条已投递的原信回复一次。取消勾选会撤销该方向的授权，离线缓存最多延迟 60 秒。'));
  const apply=actions('保存授权',()=>save('pair',{uid:first.value,other:second.value,outgoing:out.checked,incoming:inc.checked,version:v},'通信授权已更新'));
  function show(){
    const x=member(first.value),y=member(second.value);
    choices.replaceChildren();apply.disabled=true;
    if(!x||!y)return;
    if(x===y){choices.append(txt('请选择两个不同的会话。'));return;}
    out.checked=has(x.uid,y.uid);inc.checked=has(y.uid,x.uid);
    function line(from,to,ctl){
      const suffix=deliveryAvailable(from,to)?'':'（当前插件不支持该方向的投递）';
      return el('label','direction-option',ctl,from.short+' → '+to.short+suffix);
    }
    choices.append(meta('主动发信方向',el('div','',line(x,y,out),line(y,x,inc))));
    const check=()=>apply.disabled=out.checked===has(x.uid,y.uid)&&inc.checked===has(y.uid,x.uid);
    out.onchange=inc.onchange=check;
  }
  first.onchange=second.onchange=show;show();
}
$('close').onclick=closeDialog;$('close').append(icon('close'));
dialog.oncancel=()=>modalGeneration++;
$('reload').append(icon('reload'));$('reload').onclick=refresh;
$('magnifier').append(icon('find'));
$('help').onclick=()=>{modal('让会话自行注册',txt('在需要加入的会话中直接说'),el('div','meta','请把当前会话注册到 AgentHub，通信名称用「架构设计」。'),txt('Codex 使用 agent_register，DSH 使用 agenthub_register。用 whoami 查询身份不会自动登记。完成后刷新通讯录，单独设置通信授权。'));$('actions').append(btn('知道了','primary',closeDialog));};
for(const id of tabs)$(id).onclick=()=>{
  tab=id;
  if(id==='resources'){
    reading++;
    resourcePanel.reset();
    render();
    resourcePanel.load(true);
  }else{
    resetFilters();
    render();
    refresh();
  }
};
$('query').oninput=render;$('instance').onchange=render;$('status').onchange=render;
refresh();
