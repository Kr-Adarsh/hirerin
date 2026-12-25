// Exercise the real socket handlers with completion timers deliberately reversed.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('../frontend/node_modules/typescript');
const sent = [];
const microphone = [];
class Socket {
  static OPEN = 1;
  readyState = 1;
  bufferedAmount = 0;
  send(raw) {
    if (typeof raw === 'string') sent.push(JSON.parse(raw));
    else microphone.push(raw);
  }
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
// Loud non-speech and quiet speech both keep streaming without a local cutoff.
const automatic = new sandbox.exports.VoiceClient(() => {}, () => {});
automatic.connect('synthetic');
automatic.active = true;
automatic.generation = 4;
automatic.speaking = true;
automatic.context = { currentTime: 1, state: 'running', baseLatency: .02, outputLatency: .03 };
automatic.lastPlaybackReport = -Infinity;
automatic.playbackChunks = [{ phraseId: 'ongoing', start: 0, end: 2 }];
automatic.phraseEnds.set('ongoing', 2);
let stopped = 0;
automatic.playing.add({ stop() { stopped++; }, disconnect() {} });
offset = sent.length;
const firstFrame = microphone.length;
for (const amplitude of [.4, .001]) {
  for (let i = 0; i < 8; i++) automatic.frame(new Float32Array(512).fill(amplitude));
}
assert.equal(microphone.length - firstFrame, 16);
assert.equal(new DataView(microphone[firstFrame]).getInt16(0, true), Math.round(.4 * 32767));
assert.equal(new DataView(microphone[firstFrame + 8]).getInt16(0, true), Math.round(.001 * 32767));
assert.equal(stopped, 0);
assert.equal(automatic.speaking, true);
assert.equal(automatic.blocked, false);
assert.equal(automatic.phraseEnds.get('ongoing'), 2);
assert(!sent.slice(offset).some(e => e.type === 'interrupt'));
assert(sent.slice(offset).some(e => e.type === 'playback_progress' && e.generation === 4));
// Only a server clear discards playback. Its acknowledgement uses the old
// generation, and late old audio cannot restart the cancelled question.
offset = sent.length;
automatic.socket.onmessage({ data: JSON.stringify({ type: 'clear', generation: 5 }) });
assert.equal(stopped, 1);
assert.equal(automatic.generation, 5);
assert.equal(automatic.blocked, true);
assert.equal(automatic.playing.size, 0);
assert(!sent.slice(offset).some(e => e.type === 'delivered'));
automatic.socket.onmessage({ data: JSON.stringify({ type: 'audio', generation: 4, pcm: 'invalid', phrase_id: 'late' }) });
assert.equal(automatic.playing.size, 0);
console.log('Playback continuity, continuous loud/quiet PCM, VAD clear, generation fencing and acknowledgements passed.');
