/** Antigravity PreToolUse bridge. Each profile has a private ticket directory.
 * Never accept a model-supplied conversation id or an unticketed MCP call. */
import fs from 'node:fs';
import path from 'node:path';
import {randomBytes,createHash} from 'node:crypto';
import {resourceTools,resourceArgs} from '../resource-tools.mjs';
import {toolSpecs,validateToolArgs} from '../mcp-server.mjs';

const uuid=/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const ttl=30000;
const tag=()=>randomBytes(32).toString('hex');
const tools=new Map(toolSpecs(true).map(t=>[t.name,t.inputSchema]));
const messageTools=new Set(['agent_list','agent_send','agent_reply','agent_status']);
const enabled=(name,opts)=>tools.has(name)&&(!messageTools.has(name)||opts.messaging);

export function settings(env=process.env){
  const server=env.AGENTHUB_MCP_SERVER??'agenthub';
  if(!/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(server))throw Error('Invalid AgentHub MCP server name');
  return {server,messaging:env.AGENTHUB_MESSAGING==='1',diagnostics:env.AGENTHUB_DIAGNOSTICS==='1'};
}

class TicketError extends Error {
  constructor(reason){
    super('AgentHub host ticket: '+reason+'. Invoke the configured eager tool from the top-level conversation.');
    this.code='HOST_TICKET_'+reason;
    this.reason=reason;
  }
}
function fail(reason){throw new TicketError(reason);}
function folder(dir){
  if(typeof dir!=='string'||!path.isAbsolute(dir))fail('DIRECTORY');
  let stat;
  try{stat=fs.lstatSync(dir);}catch{fail('DIRECTORY');}
  if(!stat.isDirectory()||stat.isSymbolicLink()||
      (process.platform!=='win32'&&(stat.uid!==process.getuid()||(stat.mode&0o077)!==0)))fail('DIRECTORY');
  return dir;
}

// Never log unknown names, paths, exceptions, tokens, prompts, ids or argument
// values. Diagnostics are best-effort and cannot alter a decision.
function record(dir,opts,phase,name,result,reason,event){
  if(!opts.diagnostics)return;
  try{
    const f=path.join(folder(dir),'diagnostics.jsonl');
    const stat=fs.lstatSync(f,{throwIfNoEntry:false});
    if(stat&&(!stat.isFile()||stat.isSymbolicLink()||stat.nlink!==1||stat.size>=256*1024))return;
    const row={phase,tool:tools.has(name)?name:null,result,reason};
    if(phase==='hook'){
      const call=event?.toolCall;
      row.present={conversationId:typeof event?.conversationId==='string',
        rootConversationId:typeof event?.rootConversationId==='string',
        hookEventName:typeof event?.hookEventName==='string',
        toolCall:!!call&&typeof call==='object',id:typeof call?.id==='string',
        name:typeof call?.name==='string',args:!!call?.args&&typeof call.args==='object'};
    }
    fs.appendFileSync(f,JSON.stringify(row)+'\n',{mode:0o600});
  }catch{/* fail silently, never echo the file system error */}
}
export function badHook(dir){
  record(dir,{diagnostics:process.env.AGENTHUB_DIAGNOSTICS==='1'},'hook',null,'denied','INVALID_PAYLOAD');
}

function validateMessage(name,args){
  for(const [k,v] of Object.entries(args)){
    if(!v.isWellFormed()||v.includes('\0')||(k!=='query'&&!v.trim()))fail('INVALID_ARGUMENTS');
    if(k==='query'?v.length>256:Buffer.byteLength(v)>(k==='body'?8192:k==='request_id'?128:256))
      fail('ARGUMENT_TOO_LONG');
  }
  if(name==='agent_send'&&!((args.to.startsWith('ah:')&&uuid.test(args.to.slice(3)))||
     /^[A-Z][A-Z0-9]{1,7}-(?:[A-F0-9]{2}){4,32}$/.test(args.to)))fail('INVALID_TARGET');
  if((name==='agent_reply'||name==='agent_status')&&!((args.ref.startsWith('msg:')&&uuid.test(args.ref.slice(4)))||
     /^d_[a-f0-9]{32}$/.test(args.ref)))fail('INVALID_REFERENCE');
}

function fingerprint(name,args,opts){
  if(!enabled(name,opts))fail('UNSUPPORTED_TOOL');
  try{
    validateToolArgs(args,tools.get(name));
    if(messageTools.has(name))validateMessage(name,args);
    else if(name==='agent_register'){
      const label=args.name.trim();
      if(!label||[...label].length>80||/[\p{C}\p{Z}]/u.test(label.replaceAll(' ','')))fail('INVALID_NAME');
    }else if(name!=='agent_whoami'){
      resourceArgs(resourceTools.find(t=>'resource_'+t.action===name),args);
    }
  }catch(e){
    if(e instanceof TicketError)throw e;
    fail('INVALID_ARGUMENTS');
  }
  const pairs=Object.keys(args).sort().map(k=>[k,args[k]]);
  return createHash('sha256').update(JSON.stringify([opts.server,opts.messaging,name,pairs])).digest('hex');
}
function sweep(dir,now){
  for(const item of fs.readdirSync(dir,{withFileTypes:true})){
    if(!item.isFile()||!/^ah-[a-f0-9]{64}\.(pending|used)$/.test(item.name))continue;
    const f=path.join(dir,item.name);
    try{if(now-fs.statSync(f).mtimeMs>ttl+5000)fs.unlinkSync(f);}catch{/* A concurrent claimant may have moved it. */}
  }
}

export function issue(event,dir,opts=settings()){
  const caller=event?.conversationId,call=event?.toolCall;
  const prefix='mcp_'+opts.server+'_';
  const name=typeof call?.name==='string'&&call.name.startsWith(prefix)?call.name.slice(prefix.length):null;
  if(!enabled(name,opts)){
    record(dir,opts,'hook',name,'ignored',name===null?'SERVER_MISMATCH':'UNSUPPORTED_TOOL',event);
    return {};
  }
  try{
    if(event.hookEventName!=='PreToolUse')fail('WRONG_EVENT');
    if(typeof caller!=='string'||!uuid.test(caller))fail('INVALID_CONVERSATION');
    if(event.rootConversationId!==caller)fail('ROOT_REQUIRED');
    if(typeof call.id!=='string'||!call.id.trim())fail('CALL_ID_REQUIRED');
    // Antigravity App 2.43 adds UI-only toolSummary to PreToolUse. It does
    // not belong to the MCP arguments or identify the caller.
    let args=call.args;
    if(args && typeof args==='object' && !Array.isArray(args) && Object.hasOwn(args,'toolSummary')){
      if(typeof args.toolSummary!=='string')fail('INVALID_ARGUMENTS');
      const {toolSummary,...rest}=args;
      args=rest;
    }
    const hash=fingerprint(name,args,opts);
    const token=tag(),created=Date.now();
    sweep(folder(dir),created);
    fs.writeFileSync(path.join(dir,'ah-'+token+'.pending'),JSON.stringify({caller,hash,created}),{flag:'wx',mode:0o600});
    record(dir,opts,'hook',name,'issued',null,event);
    // The host retains its configured approval policy.
    return {overwrite:{agenthub_ticket:token}};
  }catch(e){
    const reason=e instanceof TicketError?e.reason:'TICKET_WRITE';
    record(dir,opts,'hook',name,'denied',reason,event);
    return {decision:'deny',reason:new TicketError(reason).message};
  }
}

export function claim(dir,name,input,opts=settings()){
  let used,moved=false;
  try{
    if(!input||typeof input!=='object'||Array.isArray(input))fail('INVALID_ARGUMENTS');
    const {agenthub_ticket:token,...args}=input;
    if(typeof token!=='string'||!/^[0-9a-f]{64}$/.test(token))fail('MISSING_OR_INVALID');
    const src=path.join(folder(dir),'ah-'+token+'.pending');
    used=path.join(dir,'ah-'+tag()+'.used');
    // Claim before parsing. A malformed or tampered call burns the ticket too.
    try{fs.renameSync(src,used);moved=true;}
    catch(e){if(e.code==='ENOENT')fail('UNKNOWN_OR_USED');throw e;}
    const info=fs.lstatSync(used);
    if(!info.isFile()||info.isSymbolicLink()||info.size>1024)fail('INVALID_RECORD');
    const {caller,hash,created}=JSON.parse(fs.readFileSync(used,'utf8'));
    const age=Date.now()-created;
    if(typeof caller!=='string'||!uuid.test(caller)||!Number.isSafeInteger(created))fail('INVALID_RECORD');
    if(age<0||age>=ttl)fail('EXPIRED');
    if(fingerprint(name,args,opts)!==hash)fail('MISMATCH');
    record(dir,opts,'mcp',name,'verified',null);
    return caller;
  }catch(e){
    const err=e instanceof TicketError?e:new TicketError('TICKET_READ');
    record(dir,opts,'mcp',name,'rejected',err.reason);
    throw err;
  }
  finally{if(moved)try{fs.unlinkSync(used);}catch{/* Used paths cannot be replayed. */}}
}
