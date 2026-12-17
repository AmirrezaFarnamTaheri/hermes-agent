import { useEffect, useState } from "react";
import { api, type SessionInfo, type SessionMessage } from "@/lib/api";
import { errorMessage } from "@/lib/api-error";

export function useSessionTranscript(session: SessionInfo) {
  const [messages, setMessages] = useState<SessionMessage[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    api
      .getSessionMessages(session.id, session.profile, signal)
      .then((resp) => {
        if (signal.aborted) return;
        setMessages(resp.messages);
      })
      .catch((err) => {
        if (!signal.aborted) setError(errorMessage(err));
      });
    return () => controller.abort();
  }, [session.id, session.profile, attempt]);

  function retry() {
    setError(null);
    setAttempt((value) => value + 1);
  }

  return { messages, error, retry };
}
