/** Launched by an enabled Antigravity App plugin, never by the model. */
import fs from 'node:fs';
import path from 'node:path';
import {setTimeout as delay} from 'node:timers/promises';
import {registerPlugin} from '../plugin.mjs';
import {makeDelivery,nativeApi} from './receiver.mjs';

const env=process.env;
const manifest=JSON.parse(fs.readFileSync(new URL('./desktop.json',import.meta.url),'utf8'));
const state=env.AGENTHUB_TICKET_DIR;
const bin=env.AGENTHUB_AGY_BIN;
const api=nativeApi(bin);
const report=(phase,r={})=>{
  if(env.AGENTHUB_DIAGNOSTICS!=='1')return;
  try {
    const f=path.join(state,'sidecar.jsonl');
    if(fs.existsSync(f)&&fs.statSync(f).size>65536)return;
    fs.appendFileSync(f,JSON.stringify({ts:Date.now(),phase,ok:r.ok,
      timeout:r.failed,stdout:r.stdout?.length,stderr:r.stderr?.length})+'\n',{mode:0o600});
  } catch {}
};
let adapter,stop=false;
const abort=new AbortController();
function shutdown(){
  stop=true;abort.abort();adapter?.close();
}
process.once('SIGTERM',shutdown);
process.once('SIGINT',shutdown);
report('started');
for(let retry=1;!stop;retry=Math.min(10,retry*2)){
  try{
    adapter=await registerPlugin({manifest,deliver:makeDelivery(api,report),
      health:async()=>!stop&&fs.existsSync(bin)});
    if(stop)await adapter.close();
    else report('attached');
    break;
  }catch{
    report('waiting');
    await delay(retry*1000,null,{signal:abort.signal}).catch(()=>{});
  }
}
