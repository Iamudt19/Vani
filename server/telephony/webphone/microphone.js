// Average each input sample into 8 kHz bins, then transfer 20 ms PCM16 frames.
// Recording stays in memory. The main thread drops frames outside listening.
class VaniMicrophone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.phase = 0; this.sum = 0; this.count = 0;
    this.frame = new Int16Array(160); this.position = 0;
  }
  process(inputs) {
    const input = inputs[0]?.[0];
    if (!input) return true;
    for (const sample of input) {
      this.sum += sample; this.count++; this.phase += 8000;
      if (this.phase >= sampleRate) {
        this.phase -= sampleRate;
        this.frame[this.position++] = Math.round(Math.max(-1, Math.min(1, this.sum / this.count)) * 32767);
        this.sum = 0; this.count = 0;
        if (this.position === 160) {
          this.port.postMessage(this.frame.buffer, [this.frame.buffer]);
          this.frame = new Int16Array(160); this.position = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor('vani-microphone', VaniMicrophone);
