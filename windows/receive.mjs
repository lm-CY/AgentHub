// The parent owns this process and the dedicated app-server, never other clients.
import '../adapters/codex/receiver.mjs';
process.stdin.once('end',()=>process.emit('SIGTERM'));
process.stdin.resume();
