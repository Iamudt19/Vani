import { useCallback, useEffect, useRef, useState } from "react";
import { MicVadStreamer } from "../audio/micVad";
import { InstantFlushAudioPlayer } from "../audio/playbackBuffer";

export type VoiceMode = "optimized" | "naive";
export type CallStatus = "idle" | "connecting" | "active" | "escalated" | "ended";

export interface TranscriptItem {
  id: string;
  role: "user" | "assistant" | "system";
  text: string;
  partial?: boolean;
  safety?: boolean;
  filler?: boolean;
  proactive?: boolean;
  ts: number;
}

export interface SmsMessage {
  id: string;
  sender: string;
  message: string;
  ts: number;
}

export interface LastLatencySample {
  turnId: string;
  clientDeltaMs: number;
  mode: VoiceMode;
}

function makeSessionId(): string {
  return `call-${Math.random().toString(36).slice(2, 10)}`;
}

export function useVoiceCall() {
  const [sessionId, setSessionId] = useState<string>(makeSessionId);
  const [status, setStatus] = useState<CallStatus>("idle");
  const [mode, setModeState] = useState<VoiceMode>("optimized");
  const [micActive, setMicActive] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [audioLevel, setAudioLevel] = useState(0);
  const [transcripts, setTranscripts] = useState<TranscriptItem[]>([]);
  const [smsList, setSmsList] = useState<SmsMessage[]>([]);
  const [lastLatency, setLastLatency] = useState<LastLatencySample | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const playerRef = useRef<InstantFlushAudioPlayer | null>(null);
  const micRef = useRef<MicVadStreamer | null>(null);
  const lastT0Ref = useRef<number | null>(null);
  const modeRef = useRef<VoiceMode>(mode);
  modeRef.current = mode;

  const appendTranscript = useCallback((item: Omit<TranscriptItem, "id" | "ts">) => {
    setTranscripts((prev) => {
      const nextItem: TranscriptItem = {
        ...item,
        id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
        ts: Date.now(),
      };
      if (prev.length > 0 && prev[prev.length - 1].partial && item.role === "user") {
        return [...prev.slice(0, -1), nextItem];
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

  const startCall = useCallback(async () => {
    setErrorMsg(null);
    const newId = makeSessionId();
    setSessionId(newId);
    setTranscripts([]);
    setLastLatency(null);
    setStatus("connecting");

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
            if (ws.readyState === WebSocket.OPEN) {
              ws.send(pcm);
            }
          },
          onSpeechStart: () => {
            player.flush();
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
        micRef.current = mic;
        setMicActive(true);
      } catch {
        setMicActive(false);
        setErrorMsg("Microphone unavailable — use quick test phrases below.");
      }
    };

    ws.onmessage = async (event) => {
      if (event.data instanceof ArrayBuffer) {
        await player.enqueuePcm16(event.data);
        return;
      }
      const msg = JSON.parse(String(event.data));
      if (msg.type === "turn_audio_start" && msg.turn_id) {
        player.markTurnAudioStart(String(msg.turn_id));
      } else if (msg.type === "flush_audio") {
        player.flush();
      } else if (msg.type === "transcript") {
        appendTranscript({
          role: msg.role || "user",
          text: msg.text,
          partial: Boolean(msg.partial),
        });
      } else if (msg.type === "assistant_text") {
        appendTranscript({
          role: "assistant",
          text: msg.text,
          safety: Boolean(msg.safety),
          filler: Boolean(msg.filler),
          proactive: Boolean(msg.proactive),
        });
        if (msg.safety) {
          setStatus("escalated");
        }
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
      } else if (msg.type === "mode_changed" && (msg.mode === "optimized" || msg.mode === "naive")) {
        setModeState(msg.mode);
      }
    };

    ws.onerror = () => {
      setErrorMsg("WebSocket connection error. Is /server/voice running on port 8001?");
    };

    ws.onclose = () => {
      setStatus((prev) => (prev === "idle" ? "idle" : "ended"));
      setMicActive(false);
      setSpeaking(false);
    };
  }, [appendTranscript, sendJson]);

  const endCall = useCallback(async () => {
    await micRef.current?.stop();
    micRef.current = null;
    await playerRef.current?.close();
    playerRef.current = null;
    wsRef.current?.close();
    wsRef.current = null;
    setMicActive(false);
    setSpeaking(false);
    setStatus("ended");
  }, []);

  const talkToPerson = useCallback(() => {
    playerRef.current?.flush();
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
      playerRef.current?.flush();
      sendJson({ type: "text_turn", text, lang, t0_ms: t0 });
    },
    [sendJson]
  );

  const requestMockOtp = useCallback(() => {
    sendJson({ type: "request_mock_otp" });
  }, [sendJson]);

  useEffect(() => {
    return () => {
      void micRef.current?.stop();
      void playerRef.current?.close();
      wsRef.current?.close();
    };
  }, []);

  return {
    sessionId,
    status,
    mode,
    micActive,
    speaking,
    audioLevel,
    transcripts,
    smsList,
    lastLatency,
    errorMsg,
    startCall,
    endCall,
    talkToPerson,
    toggleMode,
    sendTextTurn,
    requestMockOtp,
  };
}
