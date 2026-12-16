import { useEffect, useState } from "react";
import { api, type SessionInfo, type SessionMessage } from "@/lib/api";
import { errorMessage } from "@/lib/api-error";

export function useSessionTranscript(session: SessionInfo, isExpanded: boolean) {
  const [messages, setMessages] = useState<SessionMessage[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (!isExpanded || messages !== null) return;
    let cancelled = false;
    api
      .getSessionMessages(session.id, session.profile)
      .then((resp) => {
        if (cancelled) return;
        setError(null);
        setMessages(resp.messages);
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err));
      });
    return () => {
      cancelled = true;
    };
  }, [isExpanded, session.id, session.profile, messages, attempt]);

  function retry() {
    setError(null);
    setAttempt((value) => value + 1);
  }

  return { messages, error, retry };
}
