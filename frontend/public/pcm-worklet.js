class PcmRecorder extends AudioWorkletProcessor {
  constructor() {
    super();
    this.buffer = new Float32Array(16);
    this.position = 16;
    this.output = new Float32Array(512);
    this.offset = 0;
    this.step = sampleRate / 16000;
    const cutoff = Math.min(1, 1 / this.step) * 0.9;
    this.filters = Array.from({ length: 256 }, (_, phase) => {
      const filter = new Float32Array(32);
      let sum = 0;
      for (let tap = 0; tap < 32; tap++) {
        const x = tap - 15 - phase / 256;
        const sinc =
          Math.abs(x) < 1e-8
            ? cutoff
            : Math.sin(Math.PI * cutoff * x) / (Math.PI * x);
        const window =
          0.42 -
          0.5 * Math.cos((2 * Math.PI * tap) / 31) +
          0.08 * Math.cos((4 * Math.PI * tap) / 31);
        filter[tap] = sinc * window;
        sum += filter[tap];
      }
      return filter.map((value) => value / sum);
    });
  }
  process(inputs) {
    const input = inputs[0]?.[0];
    if (!input) return true;
    const combined = new Float32Array(this.buffer.length + input.length);
    combined.set(this.buffer);
    combined.set(input, this.buffer.length);
    while (this.position + 16 < combined.length) {
      const center = Math.floor(this.position);
      const filter =
        this.filters[Math.min(255, Math.floor((this.position - center) * 256))];
      let value = 0;
      for (let i = 0; i < 32; i++)
        value += combined[center - 15 + i] * filter[i];
      this.output[this.offset++] = value;
      this.position += this.step;
      if (this.offset === 512) {
        this.port.postMessage(this.output, [this.output.buffer]);
        this.output = new Float32Array(512);
        this.offset = 0;
      }
    }
    const consumed = Math.max(0, Math.floor(this.position) - 16);
    this.buffer = combined.slice(consumed);
    this.position -= consumed;
    return true;
  }
}
registerProcessor("hirerin-pcm", PcmRecorder);
