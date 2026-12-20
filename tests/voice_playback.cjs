// Exercise the real socket handlers with completion timers deliberately reversed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('../frontend/node_modules/typescript');
const sent = [];
class Socket {
  static OPEN = 1;
  readyState = 1;
  send(raw) { sent.push(JSON.parse(raw)); }
  close() {}
}
const sandbox = {
  exports: {}, WebSocket: Socket, URL,
  location: { href: 'http://localhost/i/synthetic', protocol: 'http:' },
  setTimeout, clearTimeout, performance,
};
vm.runInNewContext(ts.transpileModule(fs.readFileSync('frontend/lib/voice.ts', 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText, sandbox);
const client = new sandbox.exports.VoiceClient(() => {}, () => {});
client.connect('synthetic');
const receive = event => client.socket.onmessage({ data: JSON.stringify(event) });
receive({ type: 'ready', generation: 1 });
client.phraseEnds.set('first', 1);
client.phraseEnds.set('last', 2);
const pending = [];
client.afterPlayback = (_id, callback) => pending.push(callback);
receive({ type: 'phrase_end', generation: 1, phrase_id: 'first' });
receive({ type: 'phrase_end', generation: 1, phrase_id: 'last' });
receive({ type: 'response_end', generation: 1, turn_id: 'question' });
pending.pop()();
const delivery = sent.findIndex(e => e.type === 'delivered');
assert(delivery >= 0);
assert.deepEqual(sent.slice(delivery - 2, delivery).map(e => e.phrase_id), ['first', 'last']);
assert(sent.slice(delivery - 2, delivery + 1).every(e => e.generation === 1));
// Duplicate late phrase confirmations are safe, and an old response schedules nothing.
pending.forEach(callback => callback());
const count = pending.length;
receive({ type: 'response_end', generation: 0, turn_id: 'obsolete' });
assert.equal(pending.length, count);
client.flush();
assert.equal(client.phraseEnds.size, 0);
// Interruption acknowledges ONLY audio actually emitted, even inside a long phrase.
client.context = { currentTime: 1.0, state: 'running', baseLatency: 0.02, outputLatency: 0.03 };
client.playbackChunks = [
  { phraseId: 'partial', start: 0.2, end: 1.2 },
  { phraseId: 'queued', start: 1.2, end: 1.7 },
];
client.phraseEnds.set('partial', 1.2);
client.completePhrases.add('partial');
let offset = sent.length;
client.flush();
let progress = sent.slice(offset).filter(e => e.type === 'playback_progress');
assert.equal(progress.length, 1);
assert.equal(progress[0].phrase_id, 'partial');
assert.equal(progress[0].audio_ms, 750);
assert(!sent.slice(offset).some(e => e.type === 'played'));
// Fully played phrases are acknowledged before a delayed completion timer is discarded.
client.playbackChunks = [{ phraseId: 'completed', start: 0.1, end: 0.8 }];
client.phraseEnds.set('completed', 0.8);
client.completePhrases.add('completed');
offset = sent.length;
client.flush();
assert(sent.slice(offset).some(e => e.type === 'played' && e.phrase_id === 'completed'));
// Suspended output and obsolete sockets cannot claim that queued audio was heard.
client.context.state = 'suspended';
client.playbackChunks = [{ phraseId: 'suspended', start: 0.1, end: 0.8 }];
offset = sent.length;
client.flush();
assert.equal(sent.length, offset);
console.log('Playback ordering, partial exposure, device latency, interruption and queued-audio checks passed.');
