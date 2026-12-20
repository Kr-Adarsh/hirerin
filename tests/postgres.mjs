import EmbeddedPostgres from 'embedded-postgres';
import { existsSync, mkdirSync } from 'node:fs';
import { resolve } from 'node:path';

const directory = resolve('tests/.postgres');
mkdirSync(directory, { recursive: true });
const server = new EmbeddedPostgres({
  databaseDir: resolve(directory, 'data'), user: 'hirerin', password: 'local-test-only',
  port: 55432, persistent: true,
  postgresFlags: ['-h', '127.0.0.1', '-k', directory, '-c', 'max_connections=60'],
});
if (!existsSync(resolve(directory, 'data/PG_VERSION'))) await server.initialise();
await server.start();
const client = server.getPgClient();
await client.connect();
for (const database of ['hirerin', 'hirerin_test']) {
  const { rows } = await client.query('SELECT 1 FROM pg_database WHERE datname=$1', [database]);
  if (!rows.length) await client.query(`CREATE DATABASE ${database}`);
}
await client.end();
console.log('Hirerin local PostgreSQL ready on 127.0.0.1:55432');
let stopping = false;
for (const signal of ['SIGINT', 'SIGTERM']) process.on(signal, async () => {
  if (stopping) return;
  stopping = true;
  await server.stop();
  process.exit(0);
});
setInterval(() => {}, 60000);
