/** Local bridge for an optional Antigravity PreToolUse hook and a single
 * operator-configured MCP server. All code under this OS user is trusted. */
import fs from 'node:fs';
import path from 'node:path';
import {randomBytes,createHash} from 'node:crypto';
import {resourceTools,resourceArgs} from '../resource-tools.mjs';

const uuid=/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const ttl=30000;
const prefix='mcp_agenthub_';
const tools=new Set(['agent_register','agent_whoami',...resourceTools.map(t=>'resource_'+t.action)]);
const tag=()=>randomBytes(32).toString('hex');
const invalid=()=>Error('Missing, expired or mismatched AgentHub host ticket. Invoke the eager tool through the installed hook.');
function folder(dir){
  if(!dir||!path.isAbsolute(dir))throw invalid();
  let stat;
  try{stat=fs.lstatSync(dir);}catch{throw invalid();}
  if(!stat.isDirectory()||stat.isSymbolicLink()||
      (process.platform!=='win32'&&(stat.uid!==process.getuid()||(stat.mode&0o077)!==0)))throw invalid();
  return dir;
}
function fingerprint(name,args){
  if(!tools.has(name)||!args||typeof args!=='object'||Array.isArray(args))throw invalid();
  if(name==='agent_register'){
    if(Object.keys(args).length!==1||typeof args.name!=='string'||!args.name.trim()||[...args.name.trim()].length>80)throw invalid();
  }else if(name==='agent_whoami'){
    if(Object.keys(args).length)throw invalid();
  }else{
    resourceArgs(resourceTools.find(t=>'resource_'+t.action===name),args);
  }
  // All permitted tool arguments are primitive. Sort the top-level keys so
  // re-encoding a JSON object cannot change its identity.
  const pairs=Object.keys(args).sort().map(k=>[k,args[k]]);
  return createHash('sha256').update(JSON.stringify([name,pairs])).digest('hex');
}
function sweep(dir,now){
  for(const item of fs.readdirSync(dir,{withFileTypes:true})){
    if(!item.isFile()||!/^ah-[a-f0-9]{64}\.(pending|used)$/.test(item.name))continue;
    const f=path.join(dir,item.name);
    try{if(now-fs.statSync(f).mtimeMs>ttl+5000)fs.unlinkSync(f);}catch{/* A concurrent claimant may have moved it. */}
  }
}
export function issue(event,dir){
  const caller=event?.conversationId;
  const call=event?.toolCall;
  if(typeof call?.name!=='string'||!call.name.startsWith(prefix)||!tools.has(call.name.slice(prefix.length)))return {};
  try{
    if(event.hookEventName!=='PreToolUse'||typeof caller!=='string'||!uuid.test(caller)||
       event.rootConversationId!==caller||typeof call.id!=='string'||!call.id.trim())throw invalid();
    const hash=fingerprint(call.name.slice(prefix.length),call.args);
    const token=tag(),created=Date.now();
    sweep(folder(dir),created);
    fs.writeFileSync(path.join(dir,'ah-'+token+'.pending'),JSON.stringify({caller,hash,created}),{flag:'wx',mode:0o600});
    // No approval overrides: the host retains its configured approval policy.
    return {overwrite:{agenthub_ticket:token}};
  }catch{
    return {decision:'deny',reason:'AgentHub requires a trusted top-level conversation, a private ticket directory and unaltered tool arguments.'};
  }
}
export function claim(dir,name,{agenthub_ticket:token,...args}){
  if(typeof token!=='string'||!/^[0-9a-f]{64}$/.test(token))throw invalid();
  const src=path.join(folder(dir),'ah-'+token+'.pending');
  const used=path.join(dir,'ah-'+tag()+'.used');
  let moved=false;
  try{
    // The rename happens before reading. Only one server can claim the file.
    fs.renameSync(src,used);moved=true;
    const info=fs.lstatSync(used);
    if(!info.isFile()||info.isSymbolicLink()||info.size>1024)throw invalid();
    const {caller,hash,created}=JSON.parse(fs.readFileSync(used,'utf8'));
    const age=Date.now()-created;
    if(typeof caller!=='string'||!uuid.test(caller)||!Number.isSafeInteger(created)||age<0||age>=ttl||
       fingerprint(name,args)!==hash)throw invalid();
    return caller;
  }catch{throw invalid();}
  finally{if(moved)try{fs.unlinkSync(used);}catch{/* Used paths cannot be replayed. */}}
}
