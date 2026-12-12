import { useCallback, useEffect, useRef, useState } from "react";
import { MicVadStreamer } from "../audio/micVad";
import { InstantFlushAudioPlayer } from "../audio/playbackBuffer";

export type VoiceMode = "optimized" | "naive";
export type CallStatus = "idle" | "connecting" | "active" | "escalated" | "ended";

export interface TranscriptActionCard {
  kind: "confirmed" | "handoff" | "hold";
  title: string;
  subtitle: string;
}

export interface TranscriptItem {
  id: string;
  role: "user" | "assistant" | "system";
  text: string;
  partial?: boolean;
  safety?: boolean;
  filler?: boolean;
  proactive?: boolean;
  actionCard?: TranscriptActionCard;
  ts: number;
}

export interface SmsMessage {
  id: string;
  sender: string;
  message: string;
  ts: number;
}

export interface JudgeProof {
  staging_only: boolean;
  scheduling_adapter: string;
  session_id: string;
  booking_ref: string | null;
  patient_masked: { full_name: string | null; phone_masked: string | null };
  payments: Array<{ order_id: string; status: string; amount_inr: number; currency: string }>;
  reconciliation_cases: Array<{ case_id: string; reason: string; refund_status: string }>;
  handoffs: Array<{
    handoff_id: string;
    status: string;
    queue: string;
    assigned_owner: string;
    staff_id?: string | null;
    caller_notified_text: string;
  }>;
  timeline: Array<{ ts: string; stage: string; detail: Record<string, unknown> }>;
  latest_turn?: {
    ms_to_first_audio: number;
    time_to_useful_result_ms?: number;
    interruption_stop_ms?: number;
  } | null;
  timings_summary?: {
    p50_ms: number;
    useful_result_p50_ms?: number;
    interruption_stop_p50_ms?: number;
  };
}

export interface LastLatencySample {
  turnId: string;
  clientDeltaMs: number;
  mode: VoiceMode;
}

export interface RuleCheckItem {
  label: string;
  detail: string;
  passed: boolean;
}

export interface FrontdeskHandoff {
  handoff_id: string;
  session_id: string;
  reason: string;
  urgency: string;
  summary: string;
  status: string;
  queue: string;
  department_queue: string;
  board_status: string;
  assigned_owner: string;
  staff_id?: string | null;
  note?: string;
  caller_notified_text: string;
  ring_started_at: string;
}

export interface FrontdeskConsoleData {
  hospital_id: string;
  live_calls_count: number;
  calls_today_count: number;
  hourly_volume?: Array<{ hour: number; label: string; count: number }>;
  sessions: Array<{
    session_id: string;
    state: string;
    verified: number;
    lang: string;
    active: number;
    live_connected: boolean;
    updated_at: string;
  }>;
  department_queues: Record<string, number>;
  handoffs: FrontdeskHandoff[];
  callback_board: Record<string, FrontdeskHandoff[]>;
  records: {
    doctors: Array<Record<string, unknown>>;
    slots: Array<Record<string, unknown>>;
    beds: Array<Record<string, unknown>>;
    appointments: Array<Record<string, unknown>>;
    departments: Array<Record<string, unknown>>;
    services: Array<Record<string, unknown>>;
    nurses: Array<Record<string, unknown>>;
  };
  reviews: Array<{
    session_id: string;
    turns_count: number;
    last_intent: string | null;
    context_chips: string[];
    rules_checked: RuleCheckItem[];
    tools_ok: boolean;
    last_reply_masked: string;
  }>;
  metrics_summary?: { p50_ms?: number; p95_ms?: number; count?: number };
}

interface BrowserSpeechRecognition extends EventTarget {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  start(): void;
  stop(): void;
  onresult: ((ev: SpeechRecognitionEventLike) => void) | null;
  onerror: ((ev: { error?: string }) => void) | null;
  onend: (() => void) | null;
}

interface SpeechRecognitionEventLike {
  resultIndex: number;
  results: ArrayLike<{
    isFinal: boolean;
    0: { transcript: string };
  }>;
}

function getSpeechRecognitionCtor(): (new () => BrowserSpeechRecognition) | null {
  const w = window as unknown as {
    SpeechRecognition?: new () => BrowserSpeechRecognition;
    webkitSpeechRecognition?: new () => BrowserSpeechRecognition;
  };
  return w.SpeechRecognition ?? w.webkitSpeechRecognition ?? null;
}

function makeSessionId(): string {
  return `call-${Math.random().toString(36).slice(2, 10)}`;
}

function pickSoftVoice(voices: SpeechSynthesisVoice[], isHindi: boolean): SpeechSynthesisVoice | null {
  if (!voices.length) return null;
  const preferred = isHindi
    ? [/swara/i, /kalpana/i, /hemant/i, /hindi/i, /hi-IN/i]
    : [/aria/i, /jenny/i, /neerja/i, /samantha/i, /natural/i, /google uk english female/i, /zira/i, /female/i];
  for (const rx of preferred) {
    const match = voices.find((v) => rx.test(v.name) || rx.test(v.lang));
    if (match) return match;
  }
  return voices.find((v) => (isHindi ? v.lang.startsWith("hi") : v.lang.startsWith("en"))) ?? voices[0];
}

function speakViaBrowserTts(text: string, isHindiHint = false): void {
  if (!("speechSynthesis" in window) || !text.trim()) return;
  const utter = new SpeechSynthesisUtterance(text);
  utter.rate = 0.92;
  utter.pitch = 0.95;
  utter.volume = 0.76;
  const looksHindi =
    isHindiHint ||
    /\b(namaste|ji|aap|kal|aaj|subah|shaam|karni|hain|hoon|kripya|rahega|madad)\b/i.test(text);
  utter.lang = looksHindi ? "hi-IN" : "en-IN";
  const soft = pickSoftVoice(window.speechSynthesis.getVoices(), looksHindi);
  if (soft) utter.voice = soft;
  window.speechSynthesis.speak(utter);
}

export function useVoiceCall() {
  const [sessionId, setSessionId] = useState<string>(makeSessionId);
  const [status, setStatus] = useState<CallStatus>("idle");
  const [mode, setModeState] = useState<VoiceMode>("optimized");
  const [micActive, setMicActive] = useState(false);
  const [micMuted, setMicMuted] = useState(false);
  const [speakerMuted, setSpeakerMuted] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [audioLevel, setAudioLevel] = useState(0);
  const [transcripts, setTranscripts] = useState<TranscriptItem[]>([]);
  const [smsList, setSmsList] = useState<SmsMessage[]>([]);
  const [lastLatency, setLastLatency] = useState<LastLatencySample | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [verifiedName, setVerifiedName] = useState<string | null>(null);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [judgeProof, setJudgeProof] = useState<JudgeProof | null>(null);
  const [contextChips, setContextChips] = useState<string[]>([]);
  const [rulesChecked, setRulesChecked] = useState<RuleCheckItem[]>([]);
  const [voice, setVoiceState] = useState<string>("soft_warm");
  const [speed, setSpeedState] = useState<number>(0.9);
  const [consoleData, setConsoleData] = useState<FrontdeskConsoleData | null>(null);
  const [providerInfo, setProviderInfo] = useState<{ stt: string; tts: string }>({
    stt: "mock",
    tts: "kokoro",
  });

  const wsRef = useRef<WebSocket | null>(null);
  const playerRef = useRef<InstantFlushAudioPlayer | null>(null);
  const micRef = useRef<MicVadStreamer | null>(null);
  const recogRef = useRef<BrowserSpeechRecognition | null>(null);
  const callActiveRef = useRef(false);
  const lastT0Ref = useRef<number | null>(null);
  const modeRef = useRef<VoiceMode>(mode);
  const micMutedRef = useRef(false);
  const speakerMutedRef = useRef(false);
  const ttsProviderRef = useRef("mock");

  modeRef.current = mode;
  micMutedRef.current = micMuted;
  speakerMutedRef.current = speakerMuted;

  const speakerTimerRef = useRef<number | null>(null);

  const markSpeakerBusy = useCallback((ms = 650) => {
    micRef.current?.setSpeakerActive(true);
    if (speakerTimerRef.current !== null) {
      window.clearTimeout(speakerTimerRef.current);
    }
    speakerTimerRef.current = window.setTimeout(() => {
      micRef.current?.setSpeakerActive(false);
      speakerTimerRef.current = null;
    }, ms);
  }, []);

  const appendTranscript = useCallback((item: Omit<TranscriptItem, "id" | "ts">) => {
    setTranscripts((prev) => {
      const nextItem: TranscriptItem = {
        ...item,
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        ts: Date.now(),
      };
      if (prev.length > 0 && prev[prev.length - 1].partial) {
        if (item.role === "user") {
          return [...prev.slice(0, -1), nextItem];
        }
        return [...prev.filter((p) => !p.partial), nextItem];
      }
      return [...prev, nextItem];
    });
  }, []);

  const sendJson = useCallback((payload: Record<string, unknown>) => {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(payload));
    }
  }, []);

  const refreshConsole = useCallback(async () => {
    try {
      const res = await fetch("/api/frontdesk/console");
      if (res.ok) {
        setConsoleData((await res.json()) as FrontdeskConsoleData);
      }
    } catch {
      // ignore background poll errors
    }
  }, []);

  const updateHandoffBoard = useCallback(
    async (handoffId: string, boardStatus: string, staffId?: string, note?: string) => {
      try {
        const res = await fetch(`/api/frontdesk/handoffs/${encodeURIComponent(handoffId)}/status`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ board_status: boardStatus, staff_id: staffId, note }),
        });
        if (res.ok) {
          await refreshConsole();
        }
      } catch {
        // ignore transient UI error
      }
    },
    [refreshConsole]
  );

  const runManualAction = useCallback(
    async (action: string, payload: Record<string, unknown>) => {
      try {
        const res = await fetch("/api/frontdesk/manual-action", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ action, payload: { ...payload, session_id: sessionId } }),
        });
        const data = (await res.json()) as { ok?: boolean; result?: Record<string, unknown>; error?: string };
        if (res.ok && data.ok) {
          await refreshConsole();
          return { ok: true, result: data.result };
        }
        return { ok: false, error: data.error || "Manual action failed." };
      } catch {
        return { ok: false, error: "Network error performing manual action." };
      }
    },
    [refreshConsole, sessionId]
  );

  const setVoiceProfile = useCallback(
    (nextVoice: string, nextSpeed: number) => {
      setVoiceState(nextVoice);
      setSpeedState(nextSpeed);
      sendJson({ type: "set_voice_settings", voice: nextVoice, speed: nextSpeed });
    },
    [sendJson]
  );

  const refreshJudgeProof = useCallback(async (sid?: string) => {
    const targetId = sid || sessionId;
    if (!targetId) return;
    try {
      const res = await fetch(`/api/judge/proof/${encodeURIComponent(targetId)}`);
      if (res.ok) {
        const data = (await res.json()) as JudgeProof;
        setJudgeProof(data);
      }
    } catch {
      // Non-fatal in UI
    }
  }, [sessionId]);

  const stopSpeechRecognition = useCallback(() => {
    if (recogRef.current) {
      try {
        recogRef.current.onend = null;
        recogRef.current.stop();
      } catch {
        // Ignore
      }
      recogRef.current = null;
    }
  }, []);

  const startBrowserSpeechRecognition = useCallback(() => {
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor || recogRef.current) return;
    const recog = new Ctor();
    recog.continuous = true;
    recog.interimResults = true;
    recog.lang = "en-IN";

    recog.onresult = (event) => {
      if (micMutedRef.current) return;

      for (let i = event.resultIndex; i < event.results.length; i += 1) {
        const res = event.results[i];
        const spoken = res[0]?.transcript?.trim();
        if (!spoken || spoken.length < 2) continue;
        if (!res.isFinal) {
          appendTranscript({ role: "user", text: spoken, partial: true });
        } else {
          if ("speechSynthesis" in window && window.speechSynthesis.speaking) {
            window.speechSynthesis.cancel();
          }
          const t0 = lastT0Ref.current ?? performance.now();
          lastT0Ref.current = t0;
          const isHindi = /\b(namaste|kal|aaj|subah|shaam|karni|chahiye|hai|haan|seene|saans|mujhe|kitna|unhi|papa)\b/i.test(
            spoken
          );
          sendJson({
            type: "text_turn",
            text: spoken,
            lang: isHindi ? "hi" : "en",
            t0_ms: t0,
          });
        }
      }
    };

    recog.onerror = () => {
      // Non-fatal in environments without cloud speech service
    };

    recog.onend = () => {
      recogRef.current = null;
      if (callActiveRef.current && ttsProviderRef.current !== undefined && !micMutedRef.current) {
        setTimeout(() => {
          if (callActiveRef.current && !recogRef.current) {
            startBrowserSpeechRecognition();
          }
        }, 250);
      }
    };

    try {
      recog.start();
      recogRef.current = recog;
    } catch {
      // Ignore duplicate start
    }
  }, [sendJson]);

  const startCall = useCallback(async () => {
    setErrorMsg(null);
    const newId = makeSessionId();
    setSessionId(newId);
    setTranscripts([]);
    setLastLatency(null);
    setVerifiedName(null);
    setVerifyError(null);
    setContextChips([]);
    setRulesChecked([]);
    setStatus("connecting");
    callActiveRef.current = true;

    const player = new InstantFlushAudioPlayer(16000, (turnId, tAudioMs) => {
      sendJson({ type: "audio_played", turn_id: turnId, t_audio_ms: tAudioMs });
      if (lastT0Ref.current !== null) {
        setLastLatency({
          turnId,
          clientDeltaMs: Math.round(tAudioMs - lastT0Ref.current),
          mode: modeRef.current,
        });
      }
    });
    await player.ensureContext();
    playerRef.current = player;

    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }

    const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${window.location.host}/ws/call/${newId}`;
    const ws = new WebSocket(wsUrl);
    ws.binaryType = "arraybuffer";
    wsRef.current = ws;

    ws.onopen = async () => {
      setStatus("active");
      sendJson({ type: "set_mode", mode: modeRef.current });
      try {
        const mic = new MicVadStreamer({
          onAudioFrame: (pcm) => {
            if (ws.readyState === WebSocket.OPEN && !micMutedRef.current) {
              ws.send(pcm);
            }
          },
          onSpeechStart: () => {
            micRef.current?.setSpeakerActive(false);
            player.flush();
            if ("speechSynthesis" in window) {
              window.speechSynthesis.cancel();
            }
            sendJson({ type: "vad_start", t_ms: performance.now() });
          },
          onSpeechEnd: (t0Ms) => {
            lastT0Ref.current = t0Ms;
            sendJson({ type: "vad_end", t0_ms: t0Ms });
          },
          onLevel: (rms, isSpeaking) => {
            setAudioLevel(Math.min(1, rms * 10));
            setSpeaking(isSpeaking);
          },
        });
        await mic.start();
        mic.setMuted(micMutedRef.current);
        micRef.current = mic;
        setMicActive(true);
      } catch {
        setMicActive(false);
        setErrorMsg("Microphone unavailable — use the text input or Journey buttons below.");
      }
    };

    ws.onmessage = async (event) => {
      if (event.data instanceof ArrayBuffer) {
        markSpeakerBusy(750);
        await player.enqueuePcm16(event.data);
        return;
      }
      const msg = JSON.parse(String(event.data));
      if (msg.type === "session_ready") {
        const stt = String(msg.stt_provider || "mock");
        const tts = String(msg.tts_provider || "mock");
        ttsProviderRef.current = tts;
        setProviderInfo({ stt, tts });
        if (tts === "mock" && "speechSynthesis" in window) {
          player.setVolume(0);
        } else {
          player.setVolume(speakerMutedRef.current ? 0 : 1);
        }
        if (stt === "mock") {
          startBrowserSpeechRecognition();
        }
      } else if (msg.type === "response_start" && msg.response_id) {
        player.markResponseStart(String(msg.response_id), msg.turn_id ? String(msg.turn_id) : null);
      } else if (msg.type === "turn_audio_start" && msg.turn_id) {
        player.markTurnAudioStart(String(msg.turn_id));
      } else if (msg.type === "flush_audio") {
        player.flush(msg.cancelled_response_id ? String(msg.cancelled_response_id) : null);
        if ("speechSynthesis" in window) {
          window.speechSynthesis.cancel();
        }
        void refreshJudgeProof(newId);
      } else if (msg.type === "transcript") {
        appendTranscript({
          role: msg.role || "user",
          text: msg.text,
          partial: Boolean(msg.partial),
        });
      } else if (msg.type === "assistant_text") {
        const replyText = String(msg.text || "");
        const lower = replyText.toLowerCase();
        let actionCard: TranscriptActionCard | undefined;
        if (!msg.filler) {
          if (msg.safety || /transferring you|connecting you to (our )?(triage|billing|diagnostics|on-call|staff)|summary attached/i.test(lower)) {
            const target = /billing/i.test(lower)
              ? "Billing desk"
              : /diagnostics/i.test(lower)
                ? "Diagnostics"
                : /on-call/i.test(lower)
                  ? "On-call team"
                  : /opd/i.test(lower)
                    ? "OPD front desk"
                    : "Triage nurse line";
            actionCard = {
              kind: "handoff",
              title: `Transferred to ${target}`,
              subtitle: "Summary of the call attached",
            };
          } else if (/(booking|appointment|reschedul|cancelled).*confirmed|confirmed.*booking|rescheduled to/i.test(lower)) {
            actionCard = {
              kind: "confirmed",
              title: /reschedul/i.test(lower) ? "Reschedule Confirmed" : "Booking Confirmed",
              subtitle: "Confirmation queued via SMS",
            };
          } else if (/payment link|reserved .*hold|held your/i.test(lower)) {
            actionCard = {
              kind: "hold",
              title: "Expiring Hold Reserved",
              subtitle: "Complete payment on Phone Panel to commit",
            };
          }
        }
        appendTranscript({
          role: "assistant",
          text: replyText,
          safety: Boolean(msg.safety),
          filler: Boolean(msg.filler),
          proactive: Boolean(msg.proactive),
          actionCard,
        });
        if (!speakerMutedRef.current && ttsProviderRef.current === "mock") {
          speakViaBrowserTts(String(msg.text));
        }
        if (msg.safety) {
          setStatus("escalated");
        }
        void refreshJudgeProof(newId);
      } else if (msg.type === "mock_sms") {
        setSmsList((prev) => [
          {
            id: `${Date.now()}-${Math.random()}`,
            sender: msg.sender || "VANI-HOSP",
            message: msg.message,
            ts: Date.now(),
          },
          ...prev,
        ]);
        void refreshJudgeProof(newId);
      } else if (msg.type === "session_verified") {
        setVerifiedName(String(msg.patient_name || "Verified"));
        setVerifyError(null);
        void refreshJudgeProof(newId);
      } else if (msg.type === "verification_error") {
        setVerifyError(String(msg.error || "Verification failed"));
      } else if (msg.type === "context_update") {
        if (Array.isArray(msg.chips)) {
          setContextChips(msg.chips.map((c: unknown) => String(c)));
        }
        if (Array.isArray(msg.rules_checked)) {
          setRulesChecked(msg.rules_checked as RuleCheckItem[]);
        }
        void refreshConsole();
      } else if (msg.type === "mode_changed" && (msg.mode === "optimized" || msg.mode === "naive")) {
        setModeState(msg.mode);
      } else if (msg.type === "voice_profile_changed") {
        if (msg.voice) setVoiceState(String(msg.voice));
        if (typeof msg.speed === "number") setSpeedState(msg.speed);
      }
    };

    ws.onerror = () => {
      setErrorMsg("WebSocket connection error. Make sure /server/voice is running.");
    };

    ws.onclose = () => {
      callActiveRef.current = false;
      stopSpeechRecognition();
      setStatus((prev) => (prev === "idle" ? "idle" : "ended"));
      setMicActive(false);
      setSpeaking(false);
    };
  }, [appendTranscript, sendJson, startBrowserSpeechRecognition, stopSpeechRecognition]);

  const endCall = useCallback(async () => {
    callActiveRef.current = false;
    stopSpeechRecognition();
    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    await micRef.current?.stop();
    micRef.current = null;
    await playerRef.current?.close();
    playerRef.current = null;
    wsRef.current?.close();
    wsRef.current = null;
    setMicActive(false);
    setSpeaking(false);
    setStatus("ended");
  }, [stopSpeechRecognition]);

  const toggleMicMute = useCallback(() => {
    setMicMuted((prev) => {
      const next = !prev;
      micRef.current?.setMuted(next);
      return next;
    });
  }, []);

  const toggleSpeakerMute = useCallback(() => {
    setSpeakerMuted((prev) => {
      const next = !prev;
      if (next && "speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }
      if (ttsProviderRef.current !== "mock") {
        playerRef.current?.setVolume(next ? 0 : 1);
      }
      return next;
    });
  }, []);

  const talkToPerson = useCallback(() => {
    playerRef.current?.flush();
    if ("speechSynthesis" in window) {
      window.speechSynthesis.cancel();
    }
    sendJson({ type: "talk_to_person" });
    setStatus("escalated");
    appendTranscript({
      role: "system",
      text: "Requested transfer to human hospital staff.",
    });
  }, [appendTranscript, sendJson]);

  const toggleMode = useCallback(
    (nextMode: VoiceMode) => {
      setModeState(nextMode);
      sendJson({ type: "set_mode", mode: nextMode });
    },
    [sendJson]
  );

  const sendTextTurn = useCallback(
    (text: string, lang = "en") => {
      const t0 = performance.now();
      lastT0Ref.current = t0;
      markSpeakerBusy(900);
      playerRef.current?.flush();
      if ("speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }
      setTranscripts((prev) => prev.filter((p) => !p.partial));
      sendJson({ type: "text_turn", text, lang, t0_ms: t0 });
    },
    [markSpeakerBusy, sendJson]
  );

  const submitKeypadOtp = useCallback(
    (code: string) => {
      setVerifyError(null);
      sendJson({ type: "keypad_otp", code });
    },
    [sendJson]
  );

  const requestMockOtp = useCallback(() => {
    sendJson({ type: "request_mock_otp" });
  }, [sendJson]);

  useEffect(() => {
    void refreshConsole();
    const timer = setInterval(() => {
      void refreshConsole();
    }, 5000);
    return () => {
      clearInterval(timer);
      callActiveRef.current = false;
      stopSpeechRecognition();
      if ("speechSynthesis" in window) {
        window.speechSynthesis.cancel();
      }
      void micRef.current?.stop();
      void playerRef.current?.close();
      wsRef.current?.close();
    };
  }, [refreshConsole, stopSpeechRecognition]);

  return {
    sessionId,
    status,
    mode,
    micActive,
    micMuted,
    speakerMuted,
    speaking,
    audioLevel,
    transcripts,
    smsList,
    lastLatency,
    errorMsg,
    verifiedName,
    verifyError,
    judgeProof,
    refreshJudgeProof,
    contextChips,
    rulesChecked,
    voice,
    speed,
    setVoiceProfile,
    consoleData,
    refreshConsole,
    updateHandoffBoard,
    runManualAction,
    providerInfo,
    speechRecognitionSupported: getSpeechRecognitionCtor() !== null,
    startCall,
    endCall,
    toggleMicMute,
    toggleSpeakerMute,
    talkToPerson,
    toggleMode,
    sendTextTurn,
    submitKeypadOtp,
    requestMockOtp,
  };
}
