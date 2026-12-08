// Error display and toasts.

import { CheckCircle2, XCircle } from "lucide-react";
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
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
      </Notice>
    );
  }
  const message = error instanceof Error ? error.message : String(error);
  return (
    <Notice tone="red" title={title ?? "Something went wrong"} className={className}>
      {message}
    </Notice>
  );
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

// --- Toasts ---------------------------------------------------------------------------------

interface Toast {
  id: number;
  tone: "success" | "error";
  message: string;
}

const ToastContext = createContext<((message: string, tone?: Toast["tone"]) => void) | null>(null);

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const push = useCallback((message: string, tone: Toast["tone"] = "success") => {
    const id = Date.now() + Math.random();
    setToasts((current) => [...current, { id, tone, message }]);
    setTimeout(() => setToasts((current) => current.filter((t) => t.id !== id)), tone === "error" ? 7000 : 4000);
  }, []);
  const value = useMemo(() => push, [push]);
  return (
    <ToastContext.Provider value={value}>
      {children}
      <div className="pointer-events-none fixed right-4 bottom-4 z-50 flex w-80 flex-col gap-2" aria-live="polite">
        {toasts.map((toast) => (
          <div
            key={toast.id}
            className={cn(
              "pointer-events-auto flex items-start gap-2 rounded-md border bg-white px-4 py-3 text-sm shadow-lg",
              toast.tone === "error" ? "border-red-200" : "border-emerald-200",
            )}
          >
            {toast.tone === "error" ? (
              <XCircle className="mt-0.5 size-4 shrink-0 text-red-600" aria-hidden />
            ) : (
              <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-emerald-600" aria-hidden />
            )}
            <span className="text-slate-700">{toast.message}</span>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast() {
  const push = useContext(ToastContext);
  if (!push) throw new Error("useToast must be used inside ToastProvider");
  return push;
}
