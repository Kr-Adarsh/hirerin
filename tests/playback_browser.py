"""Render synthetic PCM through the real browser playback implementation."""

import json
import subprocess
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    source = subprocess.check_output(
        [
            "node",
            "-e",
            "const ts=require('./frontend/node_modules/typescript');const fs=require('node:fs');process.stdout.write(ts.transpileModule(fs.readFileSync('frontend/lib/voice.ts','utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2020}}).outputText)",
        ],
        text=True,
    )
    with sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path="/usr/bin/google-chrome", headless=True, args=["--no-sandbox"]
        )
        page = browser.new_page()
        page.add_script_tag(content="const exports={};" + source + ";window.VoiceClient=exports.VoiceClient;")
        results = page.evaluate("""async () => {
          const results=[];
          for(const rate of [16000,24000]) {
            const context=new OfflineAudioContext(1,48000*2,48000);
            const client=new VoiceClient(()=>{},()=>{});
            client.context=context;
            const metrics=[]; client.metric=(name,value)=>metrics.push({name,value});
            for(let offset=0;offset<rate;offset+=rate/10) {
              const buffer=new ArrayBuffer(rate/10*2), view=new DataView(buffer);
              for(let i=0;i<rate/10;i++)view.setInt16(i*2,Math.round(12000*Math.sin(2*Math.PI*600*(offset+i)/rate)),true);
              const pcm=btoa(String.fromCharCode(...new Uint8Array(buffer)));
              client.play(pcm,'synthetic',rate);
            }
            const scheduledEnd=client.nextAudio;
            const rendered=await context.startRendering();
            const samples=rendered.getChannelData(0).slice(4800,43200);
            let crossings=0;
            for(let i=1;i<samples.length;i++)if(samples[i-1]<=0&&samples[i]>0)crossings++;
            results.push({rate,frequency:crossings*48000/samples.length,scheduledEnd,gaps:metrics.filter(m=>m.name==='playback_gap_ms').length});
          }
          const scheduled=[],metrics=[];
          const client=new VoiceClient(()=>{},()=>{});
          client.context={currentTime:0,destination:{},createBuffer:()=>({getChannelData:()=>new Float32Array(1600),duration:.1}),createBufferSource:()=>({connect(){},start(time){scheduled.push(time)},disconnect(){}})};
          client.metric=(name,value)=>metrics.push({name,value});
          client.play(btoa(String.fromCharCode(...new Uint8Array(3200))),'first');
          client.context.currentTime=.24;
          client.play(btoa(String.fromCharCode(...new Uint8Array(3200))),'delayed');
          results.push({delayedGap:metrics.find(m=>m.name==='playback_gap_ms').value});
          return results;
        }""")
        browser.close()
    for result in results[:2]:
        assert abs(result["frequency"] - 600) < 2, result
        assert abs(result["scheduledEnd"] - 1.015) < 0.001 and result["gaps"] == 0, result
    assert results[2]["delayedGap"] > 100, results[2]
    output = Path("tests/artifacts/voice-quality")
    output.mkdir(parents=True, exist_ok=True)
    (output / "playback-checks.json").write_text(json.dumps(results, indent=2))
    print(
        "Browser PCM checks passed: pitch/duration preserved at 16/24 kHz; contiguous scheduling and starvation metrics."
    )


if __name__ == "__main__":
    main()
