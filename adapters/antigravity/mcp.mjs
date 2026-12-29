#!/usr/bin/env node
import {serveMcp} from '../mcp-server.mjs';
import {claim} from './tickets.mjs';

await serveMcp({
  serverName:'agenthub-antigravity-resources',
  messaging:false,
  claimTicket:(name,args)=>claim(process.env.AGENTHUB_TICKET_DIR,name,args)
});
