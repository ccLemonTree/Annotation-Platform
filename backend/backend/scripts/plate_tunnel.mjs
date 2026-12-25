// ssh-manager tunnel creation does not follow ProxyJump. Chain two loopback forwards.
import { createRequire } from 'node:module';
import { dirname, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { readFileSync } from 'node:fs';
import { connectionEnvironment } from './ssh_connection_env.mjs';

const entry = resolve(process.argv[2]);
const require = createRequire(entry);
const { Client } = await import(pathToFileURL(require.resolve('@modelcontextprotocol/sdk/client/index.js')).href);
const { StdioClientTransport } = await import(pathToFileURL(require.resolve('@modelcontextprotocol/sdk/client/stdio.js')).href);
const {jump, ...target} = JSON.parse(readFileSync(0, 'utf8'));
if (jump.host !== '10.11.12.123' || target.host !== '172.22.132.167') throw Error('Unexpected route');
const env = {
  ...connectionEnvironment(entry, 'platform_gpu', jump, 'readonly'),
  ...connectionEnvironment(entry, 'platform_terminal', {...target, host:'127.0.0.1', port:18085}, 'readonly'),
  SSH_LOG_LEVEL: 'ERROR',
};
const transport = new StdioClientTransport({ command: process.execPath, args:[entry],
  cwd: dirname(dirname(entry)), stderr:'pipe', env });
transport.stderr?.resume();
const client = new Client({name:'plate-forward',version:'1.0.0'});
async function forward(server, localPort, remoteHost, remotePort) {
  const result = await client.callTool({name:'ssh_tunnel_create', arguments:{
    type:'local', server, localHost:'127.0.0.1', localPort, remoteHost, remotePort,
  }});
  if (result.isError || !/success|created|tunnel ID/i.test(result.content[0]?.text)) {
    throw Error('Cannot open forward on ' + localPort);
  }
}
async function check() {
  const r = await fetch('http://127.0.0.1:18086/health', {signal:AbortSignal.timeout(10000)});
  if (!r.ok || (await r.json()).gpus !== 7) throw Error('GPU health check failed');
}
try {
  await client.connect(transport);
  await forward('platform_gpu', 18085, target.host, target.port);
  await forward('platform_terminal', 18086, '127.0.0.1', 18086);
  await check();
  console.log('plate-forward ready');
  if (!process.argv.includes('--check')) {
    await new Promise((done, fail) => {
      const timer = setInterval(() => check().catch(fail), 30000);
      client.onclose = () => fail(Error('SSH manager disconnected'));
      for (const signal of ['SIGTERM','SIGINT']) process.once(signal, () => { clearInterval(timer); done(); });
    });
  }
} finally {
  await client.close();
}
