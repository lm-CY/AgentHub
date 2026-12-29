#!/usr/bin/env node
import {serveMcp} from '../mcp-server.mjs';
import {claim,settings} from './tickets.mjs';

const options=settings();
await serveMcp({
  serverName:options.messaging?'agenthub-antigravity':'agenthub-antigravity-resources',
  messaging:options.messaging,
  claimTicket:(name,args)=>claim(process.env.AGENTHUB_TICKET_DIR,name,args,options)
});
