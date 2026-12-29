import {setImmediate as yieldLoop} from 'node:timers/promises';
import {exactIdentity} from './driver.mjs';

const validId = /^[A-Za-z0-9_-]{1,160}$/;
const timeout = () => Object.assign(new Error('Session discovery timed out'), {code:'DISCOVERY_TIMEOUT'});

function archive(ctx) {
  const ids = ctx.get('workspaceRegistry')?.archivedSessionIds;
  if (!Array.isArray(ids) || ids.some(id=>typeof id!=='string')) {
    throw Error('No trustworthy DSH archive listing');
  }
  return new Set(ids);
}

function visible(access, id) {
  return access.allows({kind:'session', id}) === true;
}

// Only an attributed title is safe. The summary wire field can be derived from
// the first prompt, so never use it alone, even in the controller fallback.
function label(ctx, id, session, header) {
  let title;
  try {
    if (session) {
      if (session.id===id) title=ctx.get('sessionTitle')?.get?.(session);
    } else if (header?.id===id) {
      const data=ctx.get('sessionData');
      const snapshot=data.getStatesFromCache(header,['titleSnapshot']);
      title=snapshot?.states?.titleSnapshot;
    }
  } catch { /* A missing or undecodable title must not hide other sessions. */ }
  const name=['user','provider'].includes(title?.source?.kind) &&
    typeof title.title==='string' && title.title.trim();
  return name || 'DSH · '+id.slice(-8);
}

async function enumerate(ctx,signal) {
  const controller=ctx.get('sessionController');
  const query=ctx.get('sessionQuery');
  const access=ctx.get('remoteAccess');
  const store=ctx.get('sessions');
  // The native controller applies remoteAccess AFTER computing projections.
  // Use its header source only when the very same visibility check is available.
  const fast=typeof query?.listSessions==='function' &&
    typeof access?.allows==='function' && typeof store?.get==='function' &&
    typeof ctx.get('sessionData')?.getStatesFromCache==='function';
  let rows;
  if (fast) {
    rows=await query.listSessions(signal);
  } else if (typeof controller?.list==='function') {
    ({items:rows}=await controller.list({},signal));
  } else {
    const live=ctx.get('agents')?.list?.();
    if(!Array.isArray(live))throw Error('No session listing');
    rows=[];
    for(const agent of live){
      const h=agent?.session?.header;
      if(!h||h.origin!=null||h.delegationDepth>0||h.parentSession!=null)continue;
      rows.push({sessionId:exactIdentity(agent),cwd:h.cwd});
    }
  }
  signal.throwIfAborted();
  if(!Array.isArray(rows))throw Error('No native session list');
  const archived=archive(ctx),sessions=[];
  let deadline=performance.now()+16;
  for(const row of rows) {
    if(performance.now()>=deadline) {
      await yieldLoop();
      deadline=performance.now()+16;
    }
    signal.throwIfAborted();
    const h=fast ? row?.header : row;
    const id=fast ? h?.id : h?.sessionId;
    if(!h || typeof id!=='string'||!validId.test(id) || h.origin!=null ||
       h.parentSession!=null || h.parentSessionId!=null || h.delegationDepth>0 ||
       row.formatStatus==='migration-required'||archived.has(id))continue;
    if(typeof access?.allows==='function' && !visible(access,id))continue;
    const live=store?.get?.(id);
    if(fast && !live && h.cwd===undefined)continue;
    if(sessions.length===100)return {sessions,truncated:true};
    sessions.push({native:id,display:label(ctx,id,live,fast?h:null),
                   workspace:typeof h.cwd==='string'?h.cwd:''});
  }
  return {sessions,truncated:false};
}

// Recheck the current view even on a cache hit and after yielding the event loop.
function currentView(ctx,page,requirePolicy) {
  const archived=archive(ctx),access=ctx.get('remoteAccess');
  if(requirePolicy && typeof access?.allows!=='function')throw Error('DSH policy unavailable');
  const sessions=page.sessions.filter(({native})=>!archived.has(native) &&
    (typeof access?.allows!=='function'||visible(access,native)));
  return {sessions,truncated:page.truncated};
}

// Scope previews to one plugin lifetime. Never share cached entries between
// different remote invocations. Refresh, registration and legacy requests are live.
export function createDshDiscovery(ctx,{timeoutMs=10000,ttlMs=5000}={}) {
  let cached, generation=0;
  return async function discover({fresh=true}={}) {
    const local=ctx.invocation==null && typeof ctx.get('remoteAccess')?.allows==='function';
    if(fresh===false && local && cached && performance.now()<cached.until)
      return currentView(ctx,cached.page,true);
    const rev=++generation;
    cached=undefined;
    const abort=new AbortController();
    const start=performance.now();
    let timer;
    try {
      const limit=new Promise((_,reject)=>{
        timer=setTimeout(()=>{const e=timeout();abort.abort(e);reject(e);},timeoutMs);
      });
      const page=await Promise.race([enumerate(ctx,abort.signal),limit]);
      if(performance.now()-start>timeoutMs)throw timeout();
      const checked=currentView(ctx,page,local);
      if(local && rev===generation && !checked.truncated)
        cached={page:checked,until:performance.now()+ttlMs};
      return checked;
    } finally {
      clearTimeout(timer);
    }
  };
}

export function discoverDsh(ctx,options) {
  return createDshDiscovery(ctx)(options);
}
