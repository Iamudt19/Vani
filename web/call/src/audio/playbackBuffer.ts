/**
 * Instant-flush Web Audio PCM16 playback queue with response_id gating.
 * Stops all scheduled AudioBufferSourceNodes in <10 ms on barge-in, drops
 * stale delayed chunks from cancelled response_ids, and measures t_audio.
 */

export type FirstFrameCallback = (turnId: string, tAudioMs: number) => void;

export class InstantFlushAudioPlayer {
  private ctx: AudioContext | null = null;
  private gainNode: GainNode | null = null;
  private activeSources = new Set<AudioBufferSourceNode>();
  private nextStartTime = 0;
  private readonly sampleRate: number;
  private pendingTurnId: string | null = null;
  private activeResponseId: string | null = null;
  private cancelledResponseIds = new Set<string>();
  private reportedTurns = new Set<string>();
  private onFirstFrame?: FirstFrameCallback;
  private volume = 1.0;
  public droppedStaleChunks = 0;

  constructor(sampleRate = 16000, onFirstFrame?: FirstFrameCallback) {
    this.sampleRate = sampleRate;
    this.onFirstFrame = onFirstFrame;
  }

  public setVolume(vol: number): void {
    this.volume = Math.max(0, Math.min(1, vol));
    if (this.gainNode) {
      this.gainNode.gain.value = this.volume;
    }
  }

  public async ensureContext(): Promise<AudioContext> {
    if (!this.ctx) {
      this.ctx = new AudioContext({ sampleRate: this.sampleRate });
      this.gainNode = this.ctx.createGain();
      this.gainNode.gain.value = this.volume;
      this.gainNode.connect(this.ctx.destination);
    }
    if (this.ctx.state === "suspended") {
      await this.ctx.resume();
    }
    return this.ctx;
  }

  public markResponseStart(responseId: string, turnId?: string | null): void {
    if (this.cancelledResponseIds.has(responseId)) {
      return;
    }
    this.activeResponseId = responseId;
    if (turnId) {
      this.pendingTurnId = turnId;
    }
  }

  public markTurnAudioStart(turnId: string): void {
    this.pendingTurnId = turnId;
  }

  public async enqueuePcm16(pcmBytes: ArrayBuffer): Promise<void> {
    if (pcmBytes.byteLength < 2) return;
    if (this.activeResponseId && this.cancelledResponseIds.has(this.activeResponseId)) {
      this.droppedStaleChunks += 1;
      return;
    }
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
    source.connect(this.gainNode ?? ctx.destination);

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

  public flush(cancelledResponseId?: string | null): number {
    const start = performance.now();
    if (cancelledResponseId) {
      this.cancelledResponseIds.add(cancelledResponseId);
    }
    if (this.activeResponseId) {
      this.cancelledResponseIds.add(this.activeResponseId);
    }
    this.activeResponseId = null;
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
