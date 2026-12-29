#!/usr/bin/env node
// For trusted hosts which stamp each call with a stable conversation ID. Never
// infer a conversation from a connection, model argument, process or directory.
import {serveMcp} from '../mcp-server.mjs';

const field=process.env.AGENTHUB_NATIVE_META_FIELD||'io.agenthub/nativeSessionId';
if(!['io.agenthub/nativeSessionId','threadId','conversationId','sessionId'].includes(field))
  throw Error('Unsupported host metadata field');
await serveMcp({
  serverName:'agenthub-resources',
  messaging:false,
  identify(meta){
    const id=meta?.[field];
    if(typeof id!=='string'||!/^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,159}$/.test(id))
      throw Error('Trusted per-conversation metadata is required. Check AGENTHUB_NATIVE_META_FIELD.');
    return id;
  }
});
