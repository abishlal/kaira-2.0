// Captures mic audio, downsamples to 16 kHz mono PCM16, and posts 80 ms frames (1280 samples).
class MicCapture extends AudioWorkletProcessor {
  constructor() {
    super();
    this.ratio = sampleRate / 16000;
    this.frame = new Int16Array(1280);
    this.n = 0;
    this.acc = 0;
    this.accN = 0;
    this.phase = 0;
    this.sumSq = 0;
  }

  process(inputs) {
    const ch = inputs[0] && inputs[0][0];
    if (!ch) return true;
    for (let i = 0; i < ch.length; i++) {
      // Box-filter decimation: average the input samples that fall into each output sample.
      this.acc += ch[i];
      this.accN++;
      this.phase += 1;
      if (this.phase >= this.ratio) {
        this.phase -= this.ratio;
        const s = Math.max(-1, Math.min(1, this.acc / this.accN));
        this.acc = 0;
        this.accN = 0;
        this.sumSq += s * s;
        this.frame[this.n++] = s < 0 ? s * 0x8000 : s * 0x7fff;
        if (this.n === this.frame.length) {
          const level = Math.sqrt(this.sumSq / this.n);
          const out = this.frame;
          this.port.postMessage({ pcm: out.buffer, level }, [out.buffer]);
          this.frame = new Int16Array(1280);
          this.n = 0;
          this.sumSq = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("mic-capture", MicCapture);
