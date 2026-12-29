import { createRequire } from 'node:module';
import { existsSync } from 'node:fs';
import { callerIdentity, makeDelivery } from './driver.mjs';
import { createDshDiscovery } from './discovery.mjs';
// A staged DSH package has no access to the parent source directory.
const {resourceTools,resourceArgs,resourceResult}=createRequire(import.meta.url)(
  existsSync(new URL('./resource-tools.mjs',import.meta.url))?'./resource-tools.mjs':'../resource-tools.mjs');
export const name = 'agenthub';
export const inject = ['tools'];
const string = (description, required=true) => ({type:'string',...(required?{required:true}:{}),description});
const mode = string('Delivery mode: auto, queue, or steer (optional).',false);
const defs = [
 ['agenthub_register','Only when the user explicitly asks, register this DSH session or change its communication name. Registration grants no messaging permissions. Provide name or legacy display, never both.', {name:string('User-chosen name, 1 to 80 printable characters after trimming',false),display:string('Legacy alternative to name',false),workspace:string('Workspace label',false)}, 'register'],
 ['agenthub_whoami','Check this session’s AgentHub registration and address. Never creates a registration.', {}, 'whoami'],
 ['agenthub_list','Returns {items: [...]} with yourself and authorized contacts. Resolve duplicate names with the user. Send only to a full UID or complete short address. Never registers a session.', {query:string('Optional display or UID search',false)}, 'list'],
 ['agenthub_send','Send plain-text peer data to an allowed explicit AgentHub recipient UID. Receipt is not a read receipt.', {to:string('Recipient UID from list'),body:string('Plain-text peer report or proposal'),request_id:string('Unique retry-stable request ID'),mode}, 'send'],
 ['agenthub_reply','Reply to a previously received AgentHub peer message, using its reply reference. This is not a user command.', {ref:string('Reply reference copied from envelope'),body:string('Plain-text reply'),request_id:string('Unique retry-stable request ID'),mode}, 'reply'],
 ['agenthub_status','Read the delivery status of your AgentHub message. This does not indicate a model read or answer.', {ref:string('Message receipt ID')}, 'status'],
 ...resourceTools.map(tool=>[
   'agenthub_resource_'+tool.action,tool.description,
   Object.fromEntries(Object.entries(tool.properties).map(([field,rule])=>[
     field,{...rule,...(tool.required.includes(field)?{required:true}:{})}
   ])),
   'resource',tool
 ])
];
// Preserve the array on the gateway and Codex. The DSH tool contract uses
// a named field even when a query has no matches.
const listSchema={type:'object',additionalProperties:false,properties:{
  items:{type:'array',required:true,items:{type:'object',properties:{},additionalProperties:true}}
}};
export function installTools(ctx, defineTool, ready) {
  for (const [name,description,parameters,op,resourceTool] of defs) {
    ctx.tools.register(defineTool({name,description,parameters,
      output:{schema:op==='list'?listSchema:{type:'object',additionalProperties:true,properties:{}},render:(_args,value)=>[{type:'text',text:JSON.stringify(value)}]},
      async execute(args,exec) {
        const native=callerIdentity(ctx,exec);
        const clean=resourceTool?resourceArgs(resourceTool,args??{}):{};
        if(!resourceTool){
          for (const key of Object.keys(parameters)) {
            if (args?.[key]!==undefined) clean[key]=args[key];
          }
        }
        if(op==='register'){
          if(clean.name!==undefined && clean.display!==undefined)throw new Error('请只提供 name 或旧参数 display。');
          const display=clean.name ?? clean.display;
          if(typeof display!=='string'||!display.trim()||[...display.trim()].length>80||/[\p{C}\p{Z}]/u.test(display.trim().replaceAll(' ','')))throw new Error('通信名称应为 1 至 80 个可打印字符。');
          clean.display=display.trim();
          delete clean.name;
        }
        // Even an injected `native`, `sender`, config file, or auth token argument is ignored.
        const client=await ready();
        try {
          const value=await client.rpc(op,native,clean);
          if(resourceTool)return resourceResult(value);
          if(op!=='list')return value;
          if(!Array.isArray(value))throw new Error('AgentHub 联系人列表格式异常');
          return {items:value};
        }
        catch(e){
          if(e?.code!=='NOT_REGISTERED')throw e;
          throw Object.assign(new Error('当前会话尚未登记。用户明确要求加入时，使用 agenthub_register 并提供 name，或由用户在 AgentHub 通讯录中添加。'),{code:e.code});
        }
      }
    }));
  }
}
export function apply(ctx, config = {}) {
  const path=config.gatewayFile || process.env.AGENTHUB_GATEWAY_FILE;
  if (typeof path !== 'string' || !path) throw new Error('AgentHub requires gatewayFile setting or AGENTHUB_GATEWAY_FILE');
  const anchor=ctx.get('profileContext')?.installAnchor || (process.env.DSH_INSTALL_DIR && `${process.env.DSH_INSTALL_DIR.replace(/[\\/]+$/,'')}/package.json`);
  if (typeof anchor !== 'string' || !anchor) throw new Error('AgentHub cannot locate DSH installation anchor');
  const requireHost=createRequire(anchor);
  const {defineTool}=requireHost('@deepseek-ai/dsh-tools');
  const {createUserMessage}=requireHost('@deepseek-ai/dsh-llm');
  const local=new URL('./common.mjs',import.meta.url);
  const common=existsSync(local)?local:new URL('../common.mjs',import.meta.url);
  let started;
  ctx.effect(()=>{
    let closed=false, driver;
    started=(async()=>{
      const {makeClient,serveDriver}=await import(common.href);
      const client=makeClient(path);
      driver=await serveDriver(client,makeDelivery(ctx,createUserMessage),{retryInitial:true,discover:createDshDiscovery(ctx),health:async()=>{
        try {return Array.isArray(ctx.get('workspaceRegistry')?.archivedSessionIds)
          && typeof ctx.get('sessionController')?.resolveAgent==='function'
          && typeof ctx.get('agents')?.withoutInitiator==='function';}
        catch{return false;}
      }});
      if(closed){await driver.close();throw new Error('AgentHub plugin stopped');}
      return client;
    })();
    started.catch(()=>{});
    return ()=>{closed=true;if(driver)Promise.resolve(driver.close()).catch(()=>{});};
  });
  installTools(ctx,defineTool,()=>{
    if(!started)throw new Error('AgentHub not started');
    return started;
  });
}
