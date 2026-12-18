import { readFileSync } from 'node:fs';
import vm from 'node:vm';

function run(rate, frequency) {
  const chunks = [];
  let Recorder;
  const context = vm.createContext({
    sampleRate: rate, Float32Array, Math,
    AudioWorkletProcessor: class {constructor(){this.port={postMessage: samples=>chunks.push(samples.slice())};}},
    registerProcessor: (_name, implementation)=>{Recorder=implementation;},
  });
  vm.runInContext(readFileSync('frontend/public/pcm-worklet.js','utf8'),context);
  const recorder = new Recorder();
  for(let offset=0;offset<rate*2;offset+=128) {
    const input = Float32Array.from({length:128},(_,i)=>.5*Math.sin(2*Math.PI*frequency*(offset+i)/rate));
    recorder.process([[input]]);
  }
  const all=Float32Array.from(chunks.flatMap(chunk=>Array.from(chunk)));
  const samples=all.slice(1024);
  let energy=0,crossings=0;
  for(let i=0;i<samples.length;i++) {
    energy+=samples[i]*samples[i];
    if(i&&samples[i-1]<=0&&samples[i]>0)crossings++;
  }
  return {rate,input_frequency:frequency,output_samples:all.length,rms:Math.sqrt(energy/samples.length),frequency:crossings*16000/samples.length};
}

console.log(JSON.stringify([run(16000,600),run(44100,600),run(48000,600),run(48000,12000)]));
