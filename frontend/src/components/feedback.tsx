// Error display and toasts.

import { CheckCircle2, X, XCircle } from "lucide-react";
import { createContext, useCallback, useContext, useEffect, useRef, useState, type ReactNode } from "react";
import { ApiError } from "../api/client";
import { cn } from "../lib/cn";
import { Notice } from "./ui";

/** Show an API error with the server's message and every listed problem. */
export function ErrorBox({ error, title, className }: { error: unknown; title?: string; className?: string }) {
  if (!error) return null;
  if (error instanceof ApiError) {
    const heading =
      title ?? (error.status === 403 ? "Not allowed" : error.status === 404 ? "Not found" : "Something went wrong");
    return (
      <Notice tone={error.status === 403 ? "amber" : "red"} title={heading} className={className}>
        <p>{error.message}</p>
        {error.issues.length > 0 && (
          <ul className="mt-2 list-disc space-y-0.5 pl-5">
            {error.issues.map((issue, i) => (
              <li key={i}>
                {issue.where && <span className="font-mono text-xs">{issue.where}: </span>}
                {issue.message}
              </li>
            ))}
          </ul>
        )}
        {error.requestId && (
          <p className="mt-2 text-xs opacity-75">
            Reference <span className="font-mono select-all">{error.requestId}</span>
          </p>
        )}
      </Notice>
    );
  }
  return (
    <Notice tone="red" title={title ?? "Something went wrong"} className={className}>
      {errorMessage(error)}
    </Notice>
  );
}

export function errorMessage(error: unknown): string {
  // A server fault: the reference lets support find exactly what went wrong.
  if (error instanceof ApiError && error.status >= 500 && error.requestId) {
    return `${error.message} Reference: ${error.requestId}`;
  }
  if (error instanceof Error) return error.message;
  if (typeof error === "string") return error;
  return "An unexpected error happened.";
}

// --- Toasts ---------------------------------------------------------------------------------
// Errors are announced at once (role="alert"), confirmations politely (role="status"). A toast
// stays while the pointer or keyboard focus is on the toasts, and each one can be dismissed.

interface Toast {
  id: number;
  tone: "success" | "error";
  message: string;
}

const DURATION_MS: Record<Toast["tone"], number> = { success: 5_000, error: 10_000 };

const ToastContext = createContext<((message: string, tone?: Toast["tone"]) => void) | null>(null);

function ToastItem({ toast, paused, onDismiss }: { toast: Toast; paused: boolean; onDismiss: (id: number) => void }) {
  const remaining = useRef(DURATION_MS[toast.tone]);
  useEffect(() => {
    if (paused) return;
    const started = Date.now();
    const timer = setTimeout(() => onDismiss(toast.id), remaining.current);
    return () => {
      clearTimeout(timer);
      remaining.current -= Date.now() - started;
    };
  }, [paused, onDismiss, toast.id]);

  const error = toast.tone === "error";
  return (
    <div
      className={cn(
        "toast pointer-events-auto flex items-start gap-2 rounded-control bg-paper py-3 pr-2 pl-4 text-sm shadow-[0_8px_24px_-6px_var(--color-scrim)]",
        error ? "ring-1 ring-error/25" : "ring-1 ring-success/25",
      )}
    >
      {error ? (
        <XCircle className="mt-0.5 size-4 shrink-0 text-error" aria-hidden />
      ) : (
        <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-success" aria-hidden />
      )}
      <span className="flex-1 text-ink-2">{toast.message}</span>
      <button
        type="button"
        onClick={() => onDismiss(toast.id)}
        aria-label="Dismiss"
        className="-my-1 inline-flex size-8 shrink-0 items-center justify-center rounded-control text-muted hover:bg-paper-3 hover:text-ink active:bg-paper-3"
      >
        <X className="size-4" aria-hidden />
      </button>
    </div>
  );
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const nextId = useRef(0);

  const push = useCallback((message: string, tone: Toast["tone"] = "success") => {
    const id = ++nextId.current;
    setToasts((current) => [...current, { id, tone, message }]);
  }, []);
  const dismiss = useCallback((id: number) => setToasts((current) => current.filter((t) => t.id !== id)), []);

  const paused = hovered || focused;
  const render = (tone: Toast["tone"]) =>
    toasts
      .filter((t) => t.tone === tone)
      .map((toast) => <ToastItem key={toast.id} toast={toast} paused={paused} onDismiss={dismiss} />);

  return (
    <ToastContext value={push}>
      {children}
      {/* Hover and focus only pause the timers; they are not controls. */}
      {/* oxlint-disable-next-line jsx-a11y/no-noninteractive-element-interactions */}
      <section
        aria-label="Notifications"
        className="pointer-events-none fixed right-4 bottom-4 z-50 flex w-80 flex-col gap-2"
        onPointerEnter={() => setHovered(true)}
        onPointerLeave={() => setHovered(false)}
        onFocus={() => setFocused(true)}
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget)) setFocused(false);
        }}
      >
        {/* Live regions exist before any message, so screen readers announce what is added. */}
        <div role="alert" className="flex flex-col gap-2">
          {render("error")}
        </div>
        <div role="status" className="flex flex-col gap-2">
          {render("success")}
        </div>
      </section>
    </ToastContext>
  );
}

export function useToast() {
  const push = useContext(ToastContext);
  if (!push) throw new Error("useToast must be used inside ToastProvider");
  return push;
}
