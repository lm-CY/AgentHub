import {exactIdentity} from './driver.mjs';

// No resolveAgent/resume here. Discovery is limited to host-visible session
// summaries. Minimal embedded hosts can report only already-live agents.
export async function discoverDsh(ctx){
  const controller=ctx.get('sessionController');
  let items;
  if(typeof controller?.list==='function'){
    ({items}=await controller.list({},AbortSignal.timeout(4000)));
  }else{
    const live=ctx.get('agents')?.list?.();
    if(!Array.isArray(live))throw Error('No session listing');
    items=[];
    for(const agent of live){
      const header=agent?.session?.header;
      if(!header||header.origin==='subagent'||header.delegationDepth>0)continue;
      items.push({sessionId:exactIdentity(agent),cwd:header.cwd,origin:header.origin,parentSessionId:header.parentSession});
    }
  }
  const archive=ctx.get('workspaceRegistry')?.archivedSessionIds;
  if(!Array.isArray(items)||!Array.isArray(archive)||archive.some(id=>typeof id!=='string'))
    throw Error('No trustworthy session or archive listing');
  const archived=new Set(archive),sessions=[];
  for(const row of items){
    if(!row||row.origin!=null||row.parentSessionId!=null||row.formatStatus==='migration-required')continue;
    const native=row.sessionId;
    if(typeof native!=='string'||!/^[A-Za-z0-9_-]{1,160}$/.test(native)||archived.has(native))continue;
    if(sessions.length===100)return {sessions,truncated:true};
    // A fallback title may be the first prompt. Only use a title if its
    // source is known and it comes from a session already loaded by DSH.
    const session=ctx.get('sessions')?.get?.(native);
    const title=session?.id===native?ctx.get('sessionTitle')?.get?.(session):null;
    const named=['user','provider'].includes(title?.source?.kind)&&typeof title.title==='string'&&title.title.trim();
    sessions.push({native,display:named||'DSH · '+native.slice(-8),workspace:typeof row.cwd==='string'?row.cwd:''});
  }
  return {sessions,truncated:false};
}
