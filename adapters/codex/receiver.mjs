#!/usr/bin/env node
import path from 'node:path';
import {makeClient,serveDriver} from '../common.mjs';
import {configuredInstance,makeReceiver,instanceAvailable} from './receiver-core.mjs';
import {startQueueService} from './queue-service.mjs';
const cfg=process.env.AGENTHUB_GATEWAY_FILE;
if(!cfg||!path.isAbsolute(cfg))throw new Error('Trusted launcher must supply absolute AGENTHUB_GATEWAY_FILE');
const instance=configuredInstance();
let driver,service,stopping=false;
const startup=startQueueService(instance);
async function shutdown(code){
  if(stopping)return;
  stopping=true;
  try {await driver?.close();}
  finally {
    // SIGTERM may arrive during version checking, launch or the handshake.
    const child=await startup.catch(()=>null);
    await child?.close();
    process.exit(code);
  }
}
for (const sig of ['SIGINT','SIGTERM']) process.on(sig,()=>void shutdown(0));
try{
  service=await startup;
  if(!stopping){
    // A dead child would otherwise leave a permanently unhealthy, yet running,
    // receiver. Exit only this adapter so the supervisor can restart it.
    service.exited.then(()=>shutdown(1));
    const receiver=makeReceiver(instance,service);
    driver=await serveDriver(makeClient(cfg),receiver,{
      health:async()=>instanceAvailable(instance)&&service.available(),
      discover:service.discover
    });
  }
}catch(e){
  console.error(e?.code==='UNSUPPORTED_CLI'?'Codex CLI unavailable or unsupported version':'AgentHub Codex receiver startup failed');
  await shutdown(1);
}
