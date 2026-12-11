/**
 * Instant-flush Web Audio PCM16 playback queue.
 * Tracks every scheduled AudioBufferSourceNode so barge-in flushes in <10 ms,
 * and measures t_audio = performance.now() on the exact first frame of a turn.
 */

export type FirstFrameCallback = (turnId: string, tAudioMs: number) => void;

export class InstantFlushAudioPlayer {
  private ctx: AudioContext | null = null;
  private activeSources = new Set<AudioBufferSourceNode>();
  private nextStartTime = 0;
  private readonly sampleRate: number;
  private pendingTurnId: string | null = null;
  private reportedTurns = new Set<string>();
  private onFirstFrame?: FirstFrameCallback;

  constructor(sampleRate = 16000, onFirstFrame?: FirstFrameCallback) {
    this.sampleRate = sampleRate;
    this.onFirstFrame = onFirstFrame;
  }

  public async ensureContext(): Promise<AudioContext> {
    if (!this.ctx) {
      this.ctx = new AudioContext({ sampleRate: this.sampleRate });
    }
    if (this.ctx.state === "suspended") {
      await this.ctx.resume();
    }
    return this.ctx;
  }

  public markTurnAudioStart(turnId: string): void {
    this.pendingTurnId = turnId;
  }

  public async enqueuePcm16(pcmBytes: ArrayBuffer): Promise<void> {
    if (pcmBytes.byteLength < 2) return;
    const ctx = await this.ensureContext();
    const int16 = new Int16Array(pcmBytes);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i += 1) {
      float32[i] = int16[i] / 32768;
    }

    const buffer = ctx.createBuffer(1, float32.length, this.sampleRate);
    buffer.copyToChannel(float32, 0);

    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(ctx.destination);

    const now = ctx.currentTime;
    const startAt = Math.max(now + 0.005, this.nextStartTime);
    this.nextStartTime = startAt + buffer.duration;

    this.activeSources.add(source);
    source.onended = () => {
      this.activeSources.delete(source);
    };

    const turnId = this.pendingTurnId;
    if (turnId && !this.reportedTurns.has(turnId)) {
      this.reportedTurns.add(turnId);
      const delayMs = Math.max(0, (startAt - now) * 1000);
      const tAudio = performance.now() + delayMs;
      this.onFirstFrame?.(turnId, tAudio);
    }

    source.start(startAt);
  }

  public flush(): number {
    const start = performance.now();
    for (const src of this.activeSources) {
      try {
        src.stop(0);
        src.disconnect();
      } catch {
        // Already stopped
      }
    }
    this.activeSources.clear();
    if (this.ctx) {
      this.nextStartTime = this.ctx.currentTime;
    } else {
      this.nextStartTime = 0;
    }
    this.pendingTurnId = null;
    return performance.now() - start;
  }

  public async close(): Promise<void> {
    this.flush();
    if (this.ctx) {
      await this.ctx.close();
      this.ctx = null;
    }
  }
}
