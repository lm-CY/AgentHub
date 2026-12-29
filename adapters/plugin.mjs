/** Host-side SDK. These functions never become model-callable tools. */
import {isDeepStrictEqual} from 'node:util';
import {makeClient, serveDriver} from './common.mjs';

/** Bind a manifest to one pre-provisioned gateway, then attach its callbacks.
 * The caller supplies a trusted object, not a model-generated manifest.
 * run one callback server per profile. No registration of individual sessions.
 */
export async function registerPlugin({manifest,clientFile=process.env.AGENTHUB_GATEWAY_FILE,
                                      deliver,discover,health}){
  const client=makeClient(clientFile);
  const caps=manifest?.capabilities;
  if(!caps || caps.receive!==(typeof deliver==='function') ||
      caps.discovery!==(typeof discover==='function') ||
      (health!==undefined && typeof health!=='function'))
    throw new Error('Driver callbacks must match plugin capabilities');
  const result=await client.rpc('plugin_register',null,{manifest});
  if(!result?.instance_id || !isDeepStrictEqual(result.plugin,manifest))
    throw new Error('Gateway did not confirm plugin registration');
  const driver=manifest.receiver==='none'?null:await serveDriver(client,deliver??(async()=>({
    outcome:'rejected',method:'unsupported',reason:'receive_disabled',persisted:false,wake:false
  })),{discover,health});
  return Object.freeze({
    instanceId:result.instance_id,
    plugin:result.plugin,
    rpc:client.rpc,
    close:async()=>{await driver?.close();}
  });
}
