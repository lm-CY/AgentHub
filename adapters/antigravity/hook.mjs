#!/usr/bin/env node
// Explicit eager MCP calls only. Never transmit or log the incoming payload.
import {issue,badHook} from './tickets.mjs';

const dir=process.argv[2]??process.env.AGENTHUB_TICKET_DIR;
try {
  const parts=[];
  let size=0;
  for await(const chunk of process.stdin){
    size+=chunk.length;
    if(size>2*1024*1024)throw Error('oversize');
    parts.push(chunk);
  }
  const event=JSON.parse(Buffer.concat(parts).toString('utf8'));
  process.stdout.write(JSON.stringify(issue(event,dir))+'\n');
}catch{
  badHook(dir);
  process.stdout.write(JSON.stringify({decision:'deny',reason:'AgentHub could not read its host hook payload.'})+'\n');
}
