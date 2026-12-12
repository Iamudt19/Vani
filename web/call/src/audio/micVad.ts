/**
 * In-browser microphone capture + adaptive RMS VAD tuned for ~280 ms endpointing.
 * Emits PCM16 16kHz mono chunks, speech_start (for barge-in), and speech_end (t0).
 */

export interface MicVadCallbacks {
  onAudioFrame: (pcm16: ArrayBuffer) => void;
  onSpeechStart: () => void;
  onSpeechEnd: (t0Ms: number) => void;
  onLevel?: (rms: number, speaking: boolean) => void;
}

export class MicVadStreamer {
  private stream: MediaStream | null = null;
  private ctx: AudioContext | null = null;
  private processor: ScriptProcessorNode | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private speaking = false;
  private voicedFrames = 0;
  private lastVoiceMs = 0;
  private speechStartMs = 0;
  private noiseFloor = 0.01;
  private readonly hangoverMs: number;
  private readonly targetSampleRate: number;
  private readonly callbacks: MicVadCallbacks;
  private muted = false;
  private speakerActive = false;

  constructor(callbacks: MicVadCallbacks, hangoverMs = 280, targetSampleRate = 16000) {
    this.callbacks = callbacks;
    this.hangoverMs = hangoverMs;
    this.targetSampleRate = targetSampleRate;
  }

  public setMuted(muted: boolean): void {
    this.muted = muted;
  }

  public setSpeakerActive(active: boolean): void {
    this.speakerActive = active;
  }

  public async start(): Promise<void> {
    this.stream = await navigator.mediaDevices.getUserMedia({
      audio: {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
        channelCount: 1,
      },
    });
    this.ctx = new AudioContext();
    this.source = this.ctx.createMediaStreamSource(this.stream);
    this.processor = this.ctx.createScriptProcessor(1024, 1, 1);

    const inputRate = this.ctx.sampleRate;
    this.processor.onaudioprocess = (event) => {
      if (this.muted) {
        this.callbacks.onLevel?.(0, false);
        return;
      }
      const input = event.inputBuffer.getChannelData(0);
      let sumSq = 0;
      for (let i = 0; i < input.length; i += 1) {
        sumSq += input[i] * input[i];
      }
      const rms = Math.sqrt(sumSq / input.length);
      const now = performance.now();

      const baseMin = this.speakerActive ? 0.095 : 0.032;
      const threshold = Math.max(baseMin, this.noiseFloor * (this.speakerActive ? 4.2 : 3.5));
      const reqFrames = this.speakerActive ? 4 : 3;
      if (rms > threshold) {
        this.lastVoiceMs = now;
        this.voicedFrames += 1;
        // Require consecutive voiced frames so clicks/speaker bleed don't false-barge-in
        if (!this.speaking && this.voicedFrames >= reqFrames) {
          this.speaking = true;
          this.speechStartMs = now;
          this.callbacks.onSpeechStart();
        }
      } else {
        this.voicedFrames = 0;
        if (!this.speaking) {
          this.noiseFloor = this.noiseFloor * 0.95 + rms * 0.05;
        } else if (now - this.lastVoiceMs >= this.hangoverMs) {
          this.speaking = false;
          const t0 = Math.max(this.speechStartMs, this.lastVoiceMs);
          this.callbacks.onSpeechEnd(t0);
        }
      }

      this.callbacks.onLevel?.(rms, this.speaking);
      const downsampled = downsampleTo16kPcm(input, inputRate, this.targetSampleRate);
      this.callbacks.onAudioFrame(downsampled.buffer as ArrayBuffer);
    };

    this.source.connect(this.processor);
    // Route ScriptProcessor through zero-gain node so mic input never leaks to speakers
    const silentGain = this.ctx.createGain();
    silentGain.gain.value = 0;
    this.processor.connect(silentGain);
    silentGain.connect(this.ctx.destination);
  }

  public async stop(): Promise<void> {
    this.speaking = false;
    if (this.processor) {
      this.processor.disconnect();
      this.processor = null;
    }
    if (this.source) {
      this.source.disconnect();
      this.source = null;
    }
    if (this.stream) {
      for (const track of this.stream.getTracks()) {
        track.stop();
      }
      this.stream = null;
    }
    if (this.ctx) {
      await this.ctx.close();
      this.ctx = null;
    }
  }
}

function downsampleTo16kPcm(
  input: Float32Array,
  inputRate: number,
  targetRate: number
): Int16Array {
  if (inputRate === targetRate) {
    const out = new Int16Array(input.length);
    for (let i = 0; i < input.length; i += 1) {
      const clamped = Math.max(-1, Math.min(1, input[i]));
      out[i] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
    }
    return out;
  }
  const ratio = inputRate / targetRate;
  const newLen = Math.max(1, Math.round(input.length / ratio));
  const out = new Int16Array(newLen);
  for (let i = 0; i < newLen; i += 1) {
    const start = Math.floor(i * ratio);
    const end = Math.min(input.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    let count = 0;
    for (let j = start; j < end; j += 1) {
      sum += input[j];
      count += 1;
    }
    const sample = count > 0 ? sum / count : 0;
    const clamped = Math.max(-1, Math.min(1, sample));
    out[i] = clamped < 0 ? clamped * 0x8000 : clamped * 0x7fff;
  }
  return out;
}
