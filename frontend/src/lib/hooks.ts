// Small hooks shared across screens.

import { useEffect, useState } from "react";

const APP_NAME = "ReachLoop";

/** Name the browser tab after the screen, so tabs, history and screen readers say where you are. */
export function useDocumentTitle(title: string | null | undefined): void {
  useEffect(() => {
    document.title = title ? `${title} · ${APP_NAME}` : APP_NAME;
  }, [title]);
}

/** The current time, refreshed every `intervalMs`, so "overdue" and "past" labels stay true on an open page. */
export function useNow(intervalMs = 60_000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs]);
  return now;
}
