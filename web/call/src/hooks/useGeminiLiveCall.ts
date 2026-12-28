import { useCallback, useEffect, useRef, useState } from "react";
import { GoogleGenAI, InteractionWebRTCTransport } from "@google/genai";
import type { TranscriptItem } from "./useVoiceCall";
import { reminderMailbox } from "./reminderMailbox";

export type GeminiLiveStatus = "idle" | "connecting" | "active" | "ended";

export interface GeminiUiMeta {
  step?: string;
  service?: string;
  holdUntil?: number;
  emailPreview?: string;
  booking?: string;
  paidReference?: string;
  receptionReference?: string;
  link?: string;
  safety?: boolean;
  mobileSuffix?: string;
  afterHours?: boolean;
}

interface LiveEvent {
  event_type?: string;
  transcript_id?: string;
  source?: string;
  transcription_type?: string;
  text?: string;
  call_id?: string;
  name?: string;
  arguments?: Record<string, unknown>;
  error?: { code?: string; message?: string };
}

export function useGeminiLiveCall() {
  const [status, setStatus] = useState<GeminiLiveStatus>("idle");
  const [lang, setLang] = useState<string>("en");
  const [micMuted, setMicMuted] = useState(false);
  const [speakerMuted, setSpeakerMuted] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [waiting, setWaiting] = useState(false);
  const [connectionNote, setConnectionNote] = useState("");
  const [errorMsg, setErrorMsg] = useState("");
  const [transcripts, setTranscripts] = useState<TranscriptItem[]>([]);
  const [uiMeta, setUiMeta] = useState<GeminiUiMeta>({});

  const sessionIdRef = useRef<string>("");
  const liveSessionRef = useRef<Awaited<ReturnType<GoogleGenAI["interactions"]["connect"]>> | null>(null);
  const transportRef = useRef<InteractionWebRTCTransport | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const audioElRef = useRef<HTMLAudioElement | null>(null);
  const stoppedRef = useRef(false);
  const activeTranscriptsRef = useRef<Map<string, string>>(new Map());
  const transcriptRolesRef = useRef<Map<string, "user" | "assistant">>(new Map());

  const upsertTranscript = useCallback(
    (key: string, role: "user" | "assistant", text: string, partial: boolean, safety?: boolean) => {
      const clean = text.trim();
      if (!clean) return;
      setTranscripts((prev) => {
        const idx = prev.findIndex((t) => t.id === key);
        const item: TranscriptItem = {
          id: key,
          role,
          text: clean,
          partial,
          safety: safety || (idx >= 0 ? prev[idx].safety : false),
          ts: idx >= 0 ? prev[idx].ts : Date.now(),
        };
        if (idx >= 0) {
          const copy = prev.slice();
          copy[idx] = item;
          return copy;
        }
        return [...prev, item];
      });
    },
    [],
  );

  const cleanupMedia = useCallback(() => {
    try {
      streamRef.current?.getTracks().forEach((t) => t.stop());
    } catch { /* ignore */ }
    streamRef.current = null;
    if (audioElRef.current) {
      audioElRef.current.srcObject = null;
      audioElRef.current.remove();
      audioElRef.current = null;
    }
    transportRef.current = null;
    liveSessionRef.current = null;
  }, []);

  const endCall = useCallback(async () => {
    stoppedRef.current = true;
    const s = liveSessionRef.current;
    const sid = sessionIdRef.current;
    sessionIdRef.current = "";
    try {
      if (s && typeof s.complete === "function") {
        await s.complete();
      }
    } catch { /* ignore */ }
    cleanupMedia();
    setStatus("ended");
    setSpeaking(false);
    setPlaying(false);
    setWaiting(false);
    setMicMuted(false);
    setConnectionNote("");
    if (sid) {
      try {
        await fetch("/api/end", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ session: sid }),
        });
      } catch { /* ignore */ }
    }
  }, [cleanupMedia]);

  const startCall = useCallback(async () => {
    if (status === "connecting" || status === "active") return;
    stoppedRef.current = false;
    setStatus("connecting");
    setErrorMsg("");
    setTranscripts([]);
    setUiMeta({});
    activeTranscriptsRef.current.clear();
    transcriptRolesRef.current.clear();
    setConnectionNote("Starting HD voice session…");

    try {
      // 1. Obtain a signed Vani session for grounded DB tools & bookings
      const mailbox = reminderMailbox();
      const sessRes = await fetch("/api/session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mailbox }),
      });
      if (!sessRes.ok) {
        throw new Error(`Could not initialize hospital session (HTTP ${sessRes.status}).`);
      }
      const sessData = await sessRes.json();
      const sid = String(sessData.session || "");
      sessionIdRef.current = sid;

      // 2. Ask server to create the live voice interaction & mint an ephemeral auth token
      const liveRes = await fetch("/api/gemini/live-session", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ session: sid, lang }),
      });
      const liveJson = await liveRes.json().catch(() => ({}));
      if (!liveRes.ok || !liveJson.interactionId || !liveJson.authToken) {
        throw new Error(liveJson.error || `HD voice unavailable (HTTP ${liveRes.status}).`);
      }

      if (stoppedRef.current) return;

      // 3. Acquire microphone with hardware echo cancellation
      setConnectionNote("Requesting microphone access…");
      const mediaStream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      });
      streamRef.current = mediaStream;

      const audioEl = document.createElement("audio");
      audioEl.autoplay = true;
      audioEl.muted = speakerMuted;
      audioEl.style.display = "none";
      document.body.appendChild(audioEl);
      audioElRef.current = audioEl;

      if (stoppedRef.current) {
        cleanupMedia();
        return;
      }

      // 4. Connect directly via WebRTC using the ephemeral token (API key never leaves Render)
      setConnectionNote("Connecting HD voice…");
      const clientAi = new GoogleGenAI({ apiKey: liveJson.authToken, apiVersion: "v1beta" });
      const transport = new InteractionWebRTCTransport({ mediaStream, audioElement: audioEl });
      transportRef.current = transport;

      const connectAndListen = async (interactionId: string) => {
        const session = await clientAi.interactions.connect(
          interactionId,
          { transport, api_version: "v1beta" },
          { timeout_ms: 30_000 },
        );
        liveSessionRef.current = session;
        setStatus("active");
        setConnectionNote("");

        // Prompt Vani's warm opening greeting immediately after WebRTC connects
        try {
          await session.send({
            event_type: "input",
            content: [{ type: "text", text: "The call just connected. Greet the caller warmly in one short sentence." }],
            mode: "immediate",
          });
        } catch { /* Non-fatal if greeting send races */ }

        for await (const raw of session.receive()) {
          if (stoppedRef.current) break;
          const ev = raw as unknown as LiveEvent;
          const type = ev.event_type;

          if (type === "interaction.requires_reconnection") {
            try { session.detach(); } catch { /* ignore */ }
            if (!stoppedRef.current) {
              await connectAndListen(interactionId);
            }
            return;
          }

          if (type === "output.transcript.start" || type === "output.transcript.delta" || type === "output.transcript.stop") {
            const tid = ev.transcript_id || "live";
            let role: "user" | "assistant";
            if (type === "output.transcript.start" && ev.source) {
              role = ev.source.toLowerCase() === "user" ? "user" : "assistant";
              transcriptRolesRef.current.set(tid, role);
            } else {
              role = transcriptRolesRef.current.get(tid) ?? (ev.source?.toLowerCase() === "user" ? "user" : "assistant");
            }
            const id = `${role}-${tid}`;
            const isFinal = type === "output.transcript.stop" || ev.transcription_type === "final";
            if (type === "output.transcript.start") {
              activeTranscriptsRef.current.set(id, ev.text || "");
              if (role === "user") setSpeaking(true);
              else setPlaying(true);
            } else if (type === "output.transcript.delta") {
              const prev = activeTranscriptsRef.current.get(id) || "";
              activeTranscriptsRef.current.set(id, prev + (ev.text || ""));
            } else if (type === "output.transcript.stop") {
              if (ev.text) activeTranscriptsRef.current.set(id, ev.text);
              if (role === "user") setSpeaking(false);
              else setPlaying(false);
            }
            const combined = activeTranscriptsRef.current.get(id) || "";
            if (combined.trim()) {
              upsertTranscript(id, role, combined, !isFinal);
            }
            continue;
          }

          if (type === "output.interrupted") {
            setPlaying(false);
            continue;
          }

          if (type === "function_call" && ev.call_id && ev.name) {
            setWaiting(true);
            try {
              const toolRes = await fetch("/api/gemini/live-tool", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  session: sessionIdRef.current,
                  name: ev.name,
                  arguments: ev.arguments || {},
                  lang,
                }),
              });
              const toolJson = await toolRes.json().catch(() => ({ result: { error: "Tool request failed" } }));
              if (toolJson.ui) {
                setUiMeta((prev) => ({
                  ...prev,
                  ...toolJson.ui,
                  step: typeof toolJson.ui.step === "string" ? toolJson.ui.step : prev.step,
                }));
                if (toolJson.ui.safety) {
                  setTranscripts((prev) => [
                    ...prev,
                    {
                      id: `safety-${Date.now()}`,
                      role: "assistant",
                      text: toolJson.ui.reply || "Emergency: please call 108 immediately.",
                      safety: true,
                      ts: Date.now(),
                    },
                  ]);
                }
              }
              await session.send({
                event_type: "function_result",
                call_id: ev.call_id,
                name: ev.name,
                is_error: !toolRes.ok,
                result: toolJson.result ?? {},
              });
            } catch {
              try {
                await session.send({
                  event_type: "function_result",
                  call_id: ev.call_id,
                  name: ev.name,
                  is_error: true,
                  result: { error: "Hospital database temporarily unreachable." },
                });
              } catch { /* ignore */ }
            } finally {
              setWaiting(false);
            }
            continue;
          }

          if (type === "error" && ev.error?.message) {
            setErrorMsg(ev.error.message);
          }
        }
      };

      await connectAndListen(liveJson.interactionId);
    } catch (err) {
      cleanupMedia();
      setErrorMsg(err instanceof Error ? err.message : "Could not start voice call.");
      setStatus("idle");
      setConnectionNote("");
    }
  }, [cleanupMedia, lang, speakerMuted, status, upsertTranscript]);

  const toggleMicMute = useCallback(() => {
    setMicMuted((prev) => {
      const next = !prev;
      transportRef.current?.setAudioEnabled(!next);
      return next;
    });
  }, []);

  const toggleSpeakerMute = useCallback(() => {
    setSpeakerMuted((prev) => {
      const next = !prev;
      if (audioElRef.current) audioElRef.current.muted = next;
      return next;
    });
  }, []);

  const sendTextTurn = useCallback(
    async (text: string) => {
      const clean = text.trim();
      const s = liveSessionRef.current;
      if (!clean || !s) return;
      setTranscripts((prev) => [
        ...prev,
        { id: `user-txt-${Date.now()}`, role: "user", text: clean, ts: Date.now() },
      ]);
      try {
        await s.send({
          event_type: "input",
          content: [{ type: "text", text: clean }],
          mode: "immediate",
        });
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : "Could not send message.");
      }
    },
    [],
  );

  useEffect(() => {
    return () => {
      stoppedRef.current = true;
      cleanupMedia();
    };
  }, [cleanupMedia]);

  return {
    status,
    lang,
    setLang,
    micMuted,
    speakerMuted,
    speaking,
    playing,
    waiting,
    connectionNote,
    errorMsg,
    transcripts,
    uiMeta,
    startCall,
    endCall,
    toggleMicMute,
    toggleSpeakerMute,
    sendTextTurn,
  };
}
