'use strict';
// This panel uses the operator API only. Acquiring a lease, joining a queue,
// acknowledging an offer and ordinary releases belong to the actual session.
const resourcePanel=(()=>{
  const states={FREE:'空闲',HELD:'使用中',OFFERED:'待接管',SUSPECT:'待核实',BLOCKED:'已暂停'};
  const modes={exclusive:'独占',shared:'共享读取',capacity:'限量并发'};
  const weight={SUSPECT:0,OFFERED:1,HELD:2,FREE:3,BLOCKED:4};
  const liveStates={running:'运行中',starting:'启动中',disabled:'未启用',retrying:'正在重试',missing:'组件缺失',stopped:'已停止'};
  const components={hub:'通信中枢',dsh:'DSH 网关',codex:'Codex 网关',receiver:'Codex 接收器',
    agy:'Antigravity 网关',antigravity:'Antigravity 网关'};
  const query=$('resource-query'),scope=$('resource-scope'),state=$('resource-state'),kind=$('resource-kind');
  const list=$('resource-list'), reload=$('resource-reload'), metrics=$('metrics');
  let snapshot=null, clockOffset=0, loading=false, previous='', lastRead=0;
  const all=()=>snapshot?.resources||[];
  const holders=r=>r.holders||[];
  const temporary=r=>r.kind==='temporary';
  const isLate=r=>temporary(r)&&holders(r).some(h=>h.overdue);
  const subtitle=r=>(temporary(r)?'临时':'固定')+' · '+r.scope;
  const suspect=r=>holders(r).filter(h=>h.state==='SUSPECT');
  const paused=r=>r.blocked||r.state==='BLOCKED';
  const busy=r=>Boolean(holders(r).length||r.offers.length||r.queue.length);
  const titleOf=uid=>member(uid)?.display||'未登记会话';
  const shortOf=uid=>member(uid)?.short||uid;
  const shown=e=>member(e.uid)?.display||e.display||'未知会话';
  const who=e=>[shown(e),e.short||shortOf(e.uid)].join(' · ');
  const now=()=>Date.now()/1000+clockOffset;
  const timestamp=sec=>new Date(sec*1000).toLocaleString('zh-CN',{hour12:false});
  const pill=(s,title)=>el('span','badge '+s,title||states[s]||s);
  const dt=()=>new Date().toLocaleTimeString('zh-CN',{hour12:false});
  function left(time){
    const sec=Math.ceil(time-now());
    if(sec<=0)return '时限已到';
    if(sec<60)return sec+' 秒';
    if(sec<3600)return Math.floor(sec/60)+' 分 '+sec%60+' 秒';
    return Math.floor(sec/3600)+' 小时 '+Math.floor(sec%3600/60)+' 分';
  }
  function countdown(expiry){
    if(!expiry)return el('span','dim','未设时限');
    const x=el('span','lease-time',left(expiry));
    x.title=timestamp(expiry);x.dataset.deadline=expiry;return x;
  }
  const section=(title,...parts)=>el('section','group',el('h3','',title),...parts);
  const textLine=(title,val)=>el('div','fact',el('span','dim',title),el('span','',val));
  function resourceCode(r){
    const b=copy(r.id);
    b.classList.add('resource-id');
    return b;
  }
  function badgeLine(r){
    const parts=[isLate(r)?pill('LATE','已超时'):r.overlap_busy&&r.state==='FREE'?pill('OVERLAP','路径占用'):pill(r.state)];
    if(paused(r)&&r.state!=='BLOCKED')parts.push(pill('BLOCKED'));
    if(r.state!=='SUSPECT'&&suspect(r).length)parts.push(pill('SUSPECT'));
    return el('div','hstack res-badges',...parts);
  }
  function summary(){
    const counts=[
      ['', '全部资源',all().length],
      ['HELD','使用中',all().filter(r=>holders(r).some(h=>h.state==='HELD')).length],
      ['queue','排队或待接管',all().filter(r=>r.queue.length||r.offers.length).length],
      ['SUSPECT','待核实',all().filter(r=>suspect(r).length||r.state==='SUSPECT').length]
    ];
    metrics.replaceChildren(...counts.map(([key,label,n])=>{
      const b=btn(el('span','',label),'metric '+(key||'total'),()=>{
        reset();state.value=key;draw();
      });
      b.append(el('strong','',String(n)));
      b.setAttribute('aria-pressed',String(state.value===key&&!scope.value&&!query.value&&!kind.value));
      return b;
    }));
    const current=scope.value;
    const groups=[...new Set(all().map(r=>r.scope))].sort((a,b)=>a.localeCompare(b,'zh'));
    scope.replaceChildren(option('全部分组',''),...groups.map(s=>option(s,s)));
    if(groups.includes(current))scope.value=current;
  }
  function matches(r){
    if(kind.value&&(temporary(r)?'temporary':'fixed')!==kind.value)return false;
    if(scope.value&&r.scope!==scope.value)return false;
    const s=state.value;
    if(s==='queue'&&!r.queue.length&&!r.offers.length)return false;
    if(s==='HELD'&&!holders(r).some(h=>h.state==='HELD'))return false;
    if(s==='SUSPECT'&&!suspect(r).length&&r.state!=='SUSPECT')return false;
    if(s==='BLOCKED'&&!paused(r))return false;
    if(s==='OFFERED'&&!r.offers.length)return false;
    if(s==='FREE'&&(r.state!=='FREE'||r.overlap_busy))return false;
    if(s==='OVERLAP'&&!r.overlap_busy)return false;
    if(s==='LATE'&&!isLate(r))return false;
    const q=query.value.trim().toLocaleLowerCase();
    return !q||[r.name,r.id,r.scope,...r.paths,
      ...r.members.flatMap(uid=>[titleOf(uid),shortOf(uid)]),
      ...[...holders(r),...r.offers,...r.queue].flatMap(e=>[who(e),e.purpose||''])].some(x=>x.toLocaleLowerCase().includes(q));
  }
  function resourceRow(r){
    const active=holders(r),first=suspect(r)[0]||active[0];
    const resource=btn(el('span','stack',shorten('strong',r.name),shorten('small',subtitle(r))),'resource-title',()=>detail(r));
    const count=active.length>1?' 等 '+active.length+' 人':'';
    const owner=first?el('div','stack',shorten('span',who(first)+count),shorten('small',first.purpose||modes[first.mode])):
      el('span','dim',r.offers.length?'已为队首保留':paused(r)?'暂停分配':r.overlap_busy?'检查关联资源':'无人占用');
    const upcoming=r.offers[0]||r.queue[0];
    const next=upcoming?
      el('div','stack',shorten('span',who(upcoming)),
        shorten('small',[r.offers.length&&r.offers.length+' 人待接管',r.queue.length&&r.queue.length+' 人排队'].filter(Boolean).join(' · '))):
      el('span','dim','暂无预约');
    const expiring=[...active,...r.offers].filter(x=>x.expires).sort((a,b)=>a.expires-b.expires)[0];
    const estimate=temporary(r)&&expiring?.state==='HELD';
    const remaining=estimate?el('div','stack',el('span','estimate',new Date(expiring.expires*1000).toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit',hour12:false})),
      el('small','',isLate(r)?'可协商延期':'预计结束')):
      suspect(r).length?el('span','warn','需人工核实'):
      expiring?el('div','stack',countdown(expiring.expires),el('small','',expiring.state==='OFFERED'?'接管剩余':'租约剩余')):el('span','dim','—');
    const cell=(caption,content)=>el('div','cell',el('small','mobile-caption',caption),content);
    const view=btn('查看','link',()=>detail(r));
    const row=el('div','resource-row',resource,badgeLine(r),cell('占用会话',owner),cell('下一位',next),cell(estimate?'预计结束':'最近时限',remaining),view);
    row.dataset.kind=temporary(r)?'temporary':'fixed';
    if(estimate)remaining.title=timestamp(expiring.expires);
    row.setAttribute('role','listitem');
    return row;
  }
  function reset(){
    query.value='';scope.value='';state.value='';kind.value='';
  }
  function draw(){
    summary();
    const visible=all().filter(matches).sort((a,b)=>
      (weight[a.state]-weight[b.state])||a.scope.localeCompare(b.scope,'zh')||a.name.localeCompare(b.name,'zh'));
    const header=el('div','resource-row head',...['资源 / 类型与分组','状态','占用会话 / 用途','下一位','最近时限',''].map(x=>el('span','',x)));
    header.setAttribute('role','presentation');
    list.replaceChildren(header,...visible.map(resourceRow));
    if(!visible.length){
      const empty=all().length===0;
      list.append(el('div','empty',icon('box'),el('div','',el('strong','',empty?'还没有登记资源':'没有匹配的资源')),
        txt(empty?'请在会话中让 Agent 为当前任务临时挂牌，或在这里登记长期使用的固定资源。':'请尝试其他名称或筛选条件。'),
        btn(empty?'登记固定资源':'清除筛选','secondary',()=>{if(empty)edit();else{reset();draw();}})));
    }
    $('resource-total').textContent='共 '+visible.length+' 项资源';
  }
  function setData(data){
    if(!Array.isArray(data?.resources))throw Error('未能读取资源状态，请检查中枢版本。');
    snapshot=data;
    clockOffset=Number.isFinite(data.now)?data.now-Date.now()/1000:0;
    $('resource-stamp').textContent='自动刷新 · '+dt();
  }
  function renderPanel(){
    $('title').textContent='资源看板';
    $('lead').textContent='会话可自行挂牌、预约和交接临时资源。固定资源由管理员登记。看板不会锁定文件。';
    $('add').replaceChildren(icon('add'),'登记固定资源');
    $('add').onclick=()=>edit();
    $('add').disabled=!snapshot;
    if(snapshot)draw();
    else{
      metrics.replaceChildren();scope.replaceChildren(option('全部分组',''));
      list.replaceChildren(el('div','empty','正在读取资源…'));
    }
  }
  async function load(manual=false){
    if(loading||tab!=='resources')return;
    loading=true;reload.disabled=true;
    const focus=document.activeElement;
    try{
      const [data,dir]=await Promise.all([api('resource',{action:'status'}),api('directory')]);
      if(tab!=='resources'||dialog.open)return;
      setDirectory(dir);setData(data);
      const signature=JSON.stringify([data.resources,db.version]);
      $('error').hidden=true;
      if(manual||signature!==previous){
        render();
        if(focus===query)query.focus();
      }
      previous=signature;
    }catch(e){
      if(tab==='resources'&&!dialog.open){
        err(e,'error');
        if(!snapshot)list.replaceChildren(el('div','empty',txt('暂时无法读取资源列表，请刷新。')));
        $('resource-stamp').textContent='刷新失败 · '+dt();
      }
    }finally{
      reload.disabled=false;loading=false;lastRead=Date.now();
    }
  }
  async function update(data,success){
    const gen=modalGeneration;
    const result=await api('resource',data);
    if(gen!==modalGeneration)return;
    setData(result);closeDialog();reset();
    $('error').hidden=true;render();say(success);
    previous='';lastRead=0;
  }
  function resourceTitle(r){
    return el('div','res-title',el('div','stack',el('strong','',r.name),el('small','',subtitle(r))),badgeLine(r));
  }
  function entryCard(r,e,index=0){
    const overdue=e.state==='SUSPECT',offer=e.state==='OFFERED',estimate=temporary(r)&&e.state==='HELD';
    const info=el('div','entry',
      el('div','entry-title',el('strong','',index?index+'. '+who(e):who(e)),el('small','',modes[e.mode]||e.mode)),
      e.purpose?txt(e.purpose):null,
      e.created?textLine(index?'预约时间':'申请时间',timestamp(e.created)):null,
      e.expires?textLine(estimate?'预计结束':overdue?'原到期时间':offer?'接管截止':'租约到期',timestamp(e.expires)):null,
      e.note?textLine('交接说明',e.note):null);
    if(overdue||estimate&&e.overdue)info.append(btn('核实并释放','warn',()=>clear(r,e)));
    return info;
  }
  function detail(r){
    modal('资源详情',resourceTitle(r),resourceCode(r));
    const body=$('form');
    if(temporary(r)){
      body.append(textLine('挂牌会话',titleOf(r.creator_uid)+' · '+shortOf(r.creator_uid)),
        txt('会话自行协调，预计时间仅供参考。最后一位释放且无人等候时自动撤牌。'));
      if(isLate(r))body.append(el('div','notice caution','已超过预计时间。原会话仍可延期或释放。若原会话失联，可核实任务已停止后再清理。'));
    }
    if(r.description)body.append(txt(r.description));
    if(r.paths.length)body.append(section('覆盖路径',...r.paths.map(p=>el('code','filepath',p))));
    if(r.conflicts.length){
      const others=all().filter(x=>r.conflicts.includes(x.id));
      body.append(section('关联路径',txt('以下资源覆盖了相同路径，可能影响下一次分配。'),
        ...others.map(x=>btn(x.name+' · '+x.scope,'link overlap',()=>detail(x)))));
    }
    if(suspect(r).length)body.append(el('div','notice caution','租约已过期。请先确认原会话及其后台任务均已停止使用资源。'));
    if(r.holders.length)body.append(section('当前占用 · '+r.holders.length,...r.holders.map(e=>entryCard(r,e))));
    if(r.offers.length)body.append(section('等待确认接管 · '+r.offers.length,...r.offers.map(e=>entryCard(r,e))));
    if(r.queue.length)body.append(section('预约顺序 · '+r.queue.length,...r.queue.map((e,i)=>entryCard(r,e,e.position||i+1))));
    if(!busy(r))body.append(txt('目前没有占用、接管邀请或排队预约。'));
    const settings=temporary(r)?section('预约与交接',
      textLine('接管期限',duration(r.offer_seconds)),textLine('交接通知','资源收件箱')):section('分配规则',
      textLine('并发容量',String(r.capacity)),textLine('租约时长',duration(r.lease_seconds)),
      textLine('接管期限',duration(r.offer_seconds)),textLine('交接通知',r.wake?'收件箱，可申请主动通知':'仅收件箱'));
    body.append(settings);
    const people=section((temporary(r)?'可见会话':'授权成员')+' · '+r.members.length);
    for(const uid of r.members)people.append(textLine(shortOf(uid),titleOf(uid)));
    if(!r.members.length)people.append(txt('未授予任何会话使用权。'));
    body.append(people);
    if(temporary(r)){
      $('actions').append(btn('知道了','primary',closeDialog));
      return;
    }
    if(!busy(r))$('actions').append(btn('删除资源','warn',()=>confirmResource(r,'delete')));
    $('actions').append(btn(paused(r)?'恢复分配':'暂停分配','secondary',()=>confirmResource(r,paused(r)?'unblock':'block')),
      btn('管理成员与规则','primary',()=>edit(r)));
  }
  function duration(sec){
    return sec%60?sec+' 秒':sec/60+' 分钟';
  }
  function clear(r,e){
    const checked=el('input');checked.type='checkbox';
    const note=input('仅供管理员留存，不会代原会话发信');note.maxLength=220;
    modal(temporary(r)?'核实超时挂牌':'核实过期占用',resourceTitle(r),
      meta('待核实的原使用者',who(e)),txt('请先检查后台命令、文件写入和设备是否已停止。解除占用后，排队者可能立即收到接管邀请。'),
      field('核实记录（可选）',note),el('label','direction-option',checked,'已核实原任务停止，资源可以安全交接'));
    const submit=actions('确认安全释放',()=>update({action:'clear',id:r.id,version:r.version,lease_id:e.id,confirmed:checked.checked,note:note.value.trim()},'已解除过期占用'),'danger');
    checked.onchange=()=>submit.disabled=!checked.checked;checked.onchange();
  }
  function confirmResource(r,action){
    const [name,message,done]={
      delete:['删除资源','删除后需要重新登记并授权。磁盘中的实际文件或目录不会被删除。','已删除资源'],
      block:['暂停分配','已发出的接管邀请将退回队列，保留预约顺序。覆盖路径重叠的资源也会暂停新分配。持有者仍可续期或释放，已运行的命令不会停止。','已暂停分配'],
      unblock:['恢复分配','恢复后中枢会按当前占用和排队顺序分配使用权。','已恢复分配']
    }[action];
    modal(name,resourceTitle(r),txt(message));
    actions('确认'+name,()=>update({action,id:r.id,version:r.version},done),action==='delete'?'danger':'primary');
  }
  function numeric(value,min,max){
    const x=el('input');Object.assign(x,{type:'number',min,max,step:1,value,required:true});
    x.oninput=()=>x.setCustomValidity('');return x;
  }
  function edit(r=null){
    const name=input('如：经济模块'),group=input('如：游戏开发'),description=input('如：修改价格表前请先预约',r?.description||'');
    description.maxLength=300;name.required=group.required=true;
    const paths=el('textarea');paths.rows=2;paths.placeholder='每行一个绝对路径，模块或设备可留空';
    const lease=numeric(r?.lease_seconds??1800,30,86400);
    const offer=numeric(r?.offer_seconds??300,10,3600);
    const capacity=numeric(r?.capacity??1,1,100);
    capacity.disabled=r&&busy(r);
    const wake=el('input');wake.type='checkbox';wake.checked=Boolean(r?.wake);
    const selected=new Set(r?.members||[]);
    const locked=new Set((r?.holders||[]).map(x=>x.uid));
    const members=section('授权成员');
    const counter=el('span','dim'),people=el('div','resource-members');
    function count(){counter.textContent='已选 '+selected.size+' 个会话';}
    const candidates=db.sessions.filter(x=>x.state==='active'||selected.has(x.uid));
    const search=input('搜索成员名称或短地址');
    search.oninput=()=>{
      const matches=candidates.filter(x=>(x.display+' '+x.short).toLowerCase().includes(search.value.trim().toLowerCase()));
      people.replaceChildren();
      for(const s of matches){
        const cb=el('input');cb.type='checkbox';cb.checked=selected.has(s.uid);
        cb.disabled=locked.has(s.uid);
        cb.onchange=()=>{if(cb.checked)selected.add(s.uid);else selected.delete(s.uid);count();};
        const info=el('span','stack',shorten('span',s.display),shorten('small',instanceName(inst(s.instance))+' · '+s.short));
        people.append(el('label','member-choice',cb,info,cb.disabled||s.state!=='active'?el('small','',s.state==='active'?'占用中':labels[s.state]):null));
      }
      if(!matches.length)people.append(txt(candidates.length?'未找到匹配会话。':'尚无已登记的会话，可稍后授权。'));
    };
    search.oninput();count();
    members.append(counter);
    if(candidates.length>5)members.append(search);
    members.append(people,txt('仅选中的会话可以申请使用。资源授权与通信授权分开。'));
    modal(r?'管理成员与规则':'登记固定资源',r?resourceTitle(r):field('资源名称',name));
    const body=$('form');
    if(!r)body.append(field('分组',group),field('覆盖路径（可选）',paths),el('small','','分组、名称和路径保存后无法更改。不同分组也会检查路径重叠。'));
    body.append(field('说明（可选）',description),members,
      section('分配规则',el('div','controls',field('并发容量',capacity),field('租约（秒）',lease),field('接管期限（秒）',offer)),
        txt('并发容量为 1 至 100。租约 30 至 86400 秒，接管期限 10 至 3600 秒。'),
        capacity.disabled?el('small','','现有占用和预约结束后才可调整并发容量。'):null,
        el('label','direction-option',wake,'允许预约人申请主动通知'),
        el('small','','默认只投到资源收件箱。主动通知可能启动模型回合并消耗额度。')));
    actions(r?'保存设置':'确认登记',async()=>{
      for(const x of [name,group,capacity,lease,offer]){
        if(r&&(x===name||x===group))continue;
        if(!x.reportValidity())return;
      }
      if(selected.size>256)throw Error('每项资源最多授权 256 个会话。');
      const data={members:[...selected],description:description.value.trim(),lease_seconds:lease.valueAsNumber,offer_seconds:offer.valueAsNumber,wake:wake.checked};
      if(!capacity.disabled)data.capacity=capacity.valueAsNumber;
      if(!r){
        if(!name.value.trim()||!group.value.trim())throw Error('请填写资源名称和分组。');
        const lines=paths.value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
        if(lines.length>32||lines.some(x=>Array.from(x).length>1024))throw Error('最多 32 条路径，每条不得超过 1024 个字符。');
        return update({action:'create',name:name.value.trim(),scope:group.value.trim(),paths:lines,...data},'资源已登记');
      }
      const payload={action:'update',id:r.id,version:r.version,...data};
      const removed=[...r.queue,...r.offers].filter(e=>!selected.has(e.uid));
      if(removed.length){
        modal('确认取消预约',resourceTitle(r),txt('移除这些成员后，他们的预约或接管邀请也将取消。'),...removed.map(e=>txt(who(e))));
        actions('确认移除',()=>update(payload,'成员与规则已更新'),'danger');
        return;
      }
      await update(payload,'成员与规则已更新');
    });
    if(!r)name.focus();
  }
  function help(){
    modal('占用与交接规则',
      section('临时资源 · 会话自己挂牌',txt('在已登记会话中说「请用 AgentHub 给搜索模块挂个临时牌，我要调整排序，预计 20 分钟」。已有同名牌时，请先查看并预约。'),
        txt('超过预计时间仍可延期或主动释放。等候者可以协商交接，最后一位释放且无人等候时自动撤牌。')),
      section('固定资源 · 管理员登记',txt('指定分组、覆盖的路径和可使用的会话。资源协调依赖参与者遵守约定，不会拦截外部编辑器或任意命令。')),
      section('释放和确认接管',txt('在有权查看资源的会话中发起预约。原持有人释放时可以附交接说明。接收说明需要相应方向的通信授权。轮到下一位后，需在时限内确认接管。通知默认进入资源收件箱。')),
      section('处理失联',txt('固定资源租约过期后需人工核实。确认原操作已停止后，管理员可以在资源详情中解除过期占用。')));
    $('actions').append(btn('知道了','primary',closeDialog));
  }
  function runtime(){
    const parts=db.runtime?.components||[];
    const host=section('后台组件'+(db.runtime?.version?' · '+db.runtime.version:''));
    if(parts.length&&typeof db.runtime.tray==='boolean')host.append(textLine('系统托盘',db.runtime.tray?'已启用':'未显示'));
    for(const p of parts){
      const status=p.state==='running'?'FREE':p.state==='disabled'?'BLOCKED':'SUSPECT';
      const title=Object.hasOwn(components,p.name)?components[p.name]:p.name+' 网关';
      const part=el('div','entry',el('div','entry-title',el('strong','',title),
        pill(status,liveStates[p.state]||p.state)),el('small','',(p.pid?'PID '+p.pid+' · ':'')+'重启 '+(p.restarts||0)+' 次'));
      if(p.reason)part.append(txt(p.reason));
      host.append(part);
    }
    if(!parts.length)host.append(txt(db.demo?'演示模式使用临时数据库，没有连接真实后台。':'当前通讯录没有收到后台组件的运行信息。'));
    const receivers=section('接收器',txt('接收器有响应不代表每个会话都在运行。'));
    if(!db.instances.length)receivers.append(txt('暂无已接入的实例。'));
    for(const i of db.instances)receivers.append(textLine(instanceName(i),receiverStatus(i)));
    modal('运行状态',host,receivers);
    $('actions').append(btn('刷新状态','secondary',refreshRuntime),btn('关闭面板','primary',closeDialog));
  }
  async function refreshRuntime(){
    const gen=modal('运行状态',txt('正在读取后台状态…'));
    try{
      const next=await api('directory');
      if(gen!==modalGeneration)return;
      setDirectory(next);runtime();render();
    }catch(e){
      if(gen===modalGeneration){
        $('form').replaceChildren();err(e);
        $('actions').append(btn('重试','secondary',refreshRuntime));
      }
    }
  }
  glyph.box='M3 7l9-5 9 5v10l-9 5-9-5zM3 7l9 5 9-5M12 12v10M7.5 4.5l9 5';
  scope.append(option('全部分组',''));
  state.append(option('全部状态',''),...Object.entries(states).map(([k,v])=>option(v,k)),option('临时已超时','LATE'),option('排队或待接管','queue'),option('关联路径占用','OVERLAP'));
  for(const x of [kind,scope,state])x.onchange=()=>{if(snapshot)draw();};
  query.oninput=()=>{if(snapshot)draw();};
  $('resource-find').append(icon('find'));reload.append(icon('reload'));
  reload.onclick=()=>load(true);
  $('resource-help').onclick=help;
  $('runtime').onclick=refreshRuntime;
  setInterval(()=>{
    if(tab!=='resources'||document.hidden)return;
    for(const node of list.querySelectorAll('[data-deadline]'))node.textContent=left(Number(node.dataset.deadline));
    if(!dialog.open&&Date.now()-lastRead>5000)load();
  },1000);
  return {render:renderPanel,reset,load};
})();
