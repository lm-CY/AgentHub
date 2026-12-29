#!/usr/bin/env node
import path from 'node:path';
import {makeClient,serveDriver} from '../common.mjs';
import {configuredInstance,makeReceiver,instanceAvailable} from './receiver-core.mjs';
import {startQueueService} from './queue-service.mjs';
const cfg=process.env.AGENTHUB_GATEWAY_FILE;
if(!cfg||!path.isAbsolute(cfg))throw new Error('Trusted launcher must supply absolute AGENTHUB_GATEWAY_FILE');
const instance=configuredInstance();
const service=await startQueueService(instance);
const receiver=makeReceiver(instance,service);
let driver;
try{driver=await serveDriver(makeClient(cfg),receiver,{health:async()=>instanceAvailable(instance)&&service.available(),discover:service.discover});}catch(e){await service.close();throw e;}
for (const sig of ['SIGINT','SIGTERM']) process.on(sig,async()=>{await driver.close();await service.close();process.exit(0);});
