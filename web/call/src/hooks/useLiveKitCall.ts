import { useCallback, useRef, useState } from "react";
import { Room, RoomEvent, Track } from "livekit-client";

export interface LiveKitMessage {
  id: string;
  role: "user" | "assistant" | "system";
  text: string;
  ts: number;
}

export function useLiveKitCall() {
  const [connected, setConnected] = useState(false);
  const [connecting, setConnecting] = useState(false);
  const [muted, setMuted] = useState(false);
  const [error, setError] = useState("");
  const [step, setStep] = useState("");
  const [messages, setMessages] = useState<LiveKitMessage[]>([]);
  const [bookings, setBookings] = useState<Array<{
    reference: string;
    service: string;
    resource: string;
    when: string;
    payment: string;
    status: string;
  }>>([]);
  const roomRef = useRef<Room | null>(null);
  const audioElRef = useRef<HTMLAudioElement | null>(null);

  const connect = useCallback(async () => {
    if (connected || connecting) return;
    setConnecting(true);
    setError("");
    setMessages([]);
    try {
      const res = await fetch("/api/livekit/token", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      const isJson = res.headers.get("content-type")?.includes("application/json");
      const data = isJson ? await res.json() : null;
      if (!res.ok || !data?.url || !data?.token) {
        throw new Error(
          data?.error ||
            `LiveKit token endpoint unavailable (HTTP ${res.status}). Render may be redeploying or restarting.`,
        );
      }
      const room = new Room({ adaptiveStream: true, dynacast: true });
      roomRef.current = room;

      room.on(RoomEvent.TrackSubscribed, (track) => {
        if (track.kind === Track.Kind.Audio) {
          const el = track.attach();
          el.autoplay = true;
          audioElRef.current?.remove();
          audioElRef.current = el;
          document.body.appendChild(el);
        }
      });

      room.on(RoomEvent.DataReceived, (payload) => {
        try {
          const msg = JSON.parse(new TextDecoder().decode(payload));
          if (msg.text && (msg.role === "user" || msg.role === "assistant")) {
            setMessages((prev) => [
              ...prev,
              { id: crypto.randomUUID(), role: msg.role, text: msg.text, ts: Date.now() },
            ]);
          }
          if (typeof msg.step === "string") setStep(msg.step);
          if (Array.isArray(msg.bookings)) setBookings(msg.bookings);
        } catch {
          // Ignore non-JSON packets
        }
      });

      room.on(RoomEvent.Disconnected, () => {
        setConnected(false);
        setMuted(false);
        audioElRef.current?.remove();
        audioElRef.current = null;
        roomRef.current = null;
      });

      await room.connect(data.url, data.token);
      await room.localParticipant.setMicrophoneEnabled(true);
      setConnected(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not connect to LiveKit call.");
      roomRef.current?.disconnect();
      roomRef.current = null;
    } finally {
      setConnecting(false);
    }
  }, [connected, connecting]);

  const disconnect = useCallback(() => {
    roomRef.current?.disconnect();
    roomRef.current = null;
    audioElRef.current?.remove();
    audioElRef.current = null;
    setConnected(false);
    setMuted(false);
    setStep("");
  }, []);

  const toggleMute = useCallback(async () => {
    const room = roomRef.current;
    if (!room) return;
    const next = !muted;
    await room.localParticipant.setMicrophoneEnabled(!next);
    setMuted(next);
  }, [muted]);

  const sendTextTurn = useCallback(async (text: string) => {
    const room = roomRef.current;
    if (!room || !text.trim()) return;
    const encoded = new TextEncoder().encode(JSON.stringify({ type: "text_turn", text: text.trim() }));
    await room.localParticipant.publishData(encoded, { reliable: true });
  }, []);

  return {
    connected,
    connecting,
    muted,
    error,
    step,
    messages,
    bookings,
    connect,
    disconnect,
    toggleMute,
    sendTextTurn,
  };
}
