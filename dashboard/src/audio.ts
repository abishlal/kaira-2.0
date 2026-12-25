/** Mic capture (16 kHz PCM16 frames) and gapless playback of the backend's 24 kHz PCM16 speech. */

export class Mic {
  private ctx: AudioContext | null = null;
  private stream: MediaStream | null = null;
  private node: AudioWorkletNode | null = null;
  level = 0;

  async start(onFrame: (pcm: ArrayBuffer) => void): Promise<void> {
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
    this.ctx = new AudioContext();
    await this.ctx.audioWorklet.addModule("/mic-worklet.js");
    const src = this.ctx.createMediaStreamSource(this.stream);
    this.node = new AudioWorkletNode(this.ctx, "mic-capture");
    this.node.port.onmessage = (e: MessageEvent<{ pcm: ArrayBuffer; level: number }>) => {
      this.level = this.level * 0.5 + e.data.level * 0.5;
      onFrame(e.data.pcm);
    };
    // Keep the node pulled by the graph without making any sound.
    const mute = this.ctx.createGain();
    mute.gain.value = 0;
    src.connect(this.node).connect(mute).connect(this.ctx.destination);
  }

  stop(): void {
    this.node?.disconnect();
    this.stream?.getTracks().forEach((t) => t.stop());
    void this.ctx?.close();
    this.ctx = this.stream = this.node = null;
    this.level = 0;
  }
}

export class Player {
  private ctx: AudioContext | null = null;
  private analyser: AnalyserNode | null = null;
  private sources = new Set<AudioBufferSourceNode>();
  private nextTime = 0;
  private ended = true;
  private data = new Float32Array(1024);
  onStarted: () => void = () => {};
  onDrained: () => void = () => {};

  constructor(private rate = 24000) {}

  /** Must run inside a user gesture once (browser autoplay rules). */
  unlock(): void {
    if (!this.ctx) {
      // Same rate as the speech, so the pieces of a sentence join up without clicks.
      this.ctx = new AudioContext({ sampleRate: this.rate, latencyHint: "interactive" });
      this.analyser = this.ctx.createAnalyser();
      this.analyser.fftSize = 1024;
      this.analyser.connect(this.ctx.destination);
    }
    void this.ctx.resume();
  }

  enqueue(pcm: ArrayBuffer): void {
    this.unlock();
    const ctx = this.ctx!;
    const ints = new Int16Array(pcm);
    if (!ints.length) return;
    const buf = ctx.createBuffer(1, ints.length, this.rate);
    const ch = buf.getChannelData(0);
    for (let i = 0; i < ints.length; i++) ch[i] = ints[i] / 32768;
    const src = ctx.createBufferSource();
    src.buffer = buf;
    src.connect(this.analyser!);
    // Speech arrives in 0.2 s pieces; the small lead covers uneven delivery on mobile networks.
    // Rounded to whole samples so consecutive pieces line up exactly.
    const start = Math.ceil(Math.max(ctx.currentTime + 0.08, this.nextTime) * this.rate - 0.001) / this.rate;
    src.start(start);
    this.nextTime = start + buf.duration;
    if (this.ended) this.onStarted();
    this.ended = false;
    this.sources.add(src);
    src.onended = () => {
      this.sources.delete(src);
      this.checkDrained();
    };
  }

  /** Two-note chime before a reminder; pushes queued speech back so they don't overlap. */
  chime(): void {
    this.unlock();
    const ctx = this.ctx!;
    const t = ctx.currentTime + 0.02;
    [880, 1318.5].forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.value = freq;
      const start = t + i * 0.18;
      gain.gain.setValueAtTime(0, start);
      gain.gain.linearRampToValueAtTime(0.25, start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.001, start + 0.5);
      osc.connect(gain).connect(ctx.destination);
      osc.start(start);
      osc.stop(start + 0.55);
    });
    this.nextTime = Math.max(this.nextTime, t + 0.75);
  }

  /** Backend finished sending this reply. */
  markEnd(): void {
    this.ended = true;
    this.checkDrained();
  }

  stop(): void {
    for (const s of this.sources) {
      s.onended = null;
      try {
        s.stop();
      } catch {
        /* already stopped */
      }
    }
    this.sources.clear();
    this.nextTime = 0;
    this.ended = true;
  }

  get playing(): boolean {
    return this.sources.size > 0;
  }

  level(): number {
    if (!this.analyser || !this.sources.size) return 0;
    this.analyser.getFloatTimeDomainData(this.data);
    let sum = 0;
    for (let i = 0; i < this.data.length; i++) sum += this.data[i] * this.data[i];
    return Math.sqrt(sum / this.data.length);
  }

  private checkDrained(): void {
    if (this.ended && this.sources.size === 0) this.onDrained();
  }
}
