import { useMemo, useState } from "react";

export function useProfileDraft<T>(profile: string, initial: () => T) {
  const [drafts, setDrafts] = useState(() => new Map<string, T>());
  const form = useMemo(() => drafts.get(profile) ?? initial(), [drafts, profile, initial]);
  function update(next: T) {
    setDrafts(previous => new Map(previous).set(profile, next));
  }
  return [form, update] as const;
}
