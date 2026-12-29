#!/usr/bin/env node
import {serveMcp} from '../mcp-server.mjs';

const uuid=/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
await serveMcp({
  serverName:'agenthub-codex',
  identify(meta){
    const id=meta?.threadId;
    if(typeof id!=='string'||!uuid.test(id))throw Error('No authenticated Codex thread identity in call metadata; fail closed');
    return id;
  }
});
