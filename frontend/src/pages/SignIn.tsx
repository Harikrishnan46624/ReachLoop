import { KeyRound } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useSession } from "../auth/session";
import { ErrorBox } from "../components/feedback";
import { Logo } from "../components/Logo";
import { Button, Checkbox, Field, Input, Notice } from "../components/ui";
import { useDocumentTitle } from "../lib/hooks";

export function SignIn() {
  const { signIn, notice } = useSession();
  const [key, setKey] = useState("");
  const [remember, setRemember] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  useDocumentTitle("Sign in");

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await signIn(key, remember);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="min-h-dvh bg-paper-2">
      <div className="mx-auto grid min-h-dvh max-w-5xl content-center gap-10 px-4 py-12 sm:px-8 md:grid-cols-[minmax(0,1fr)_25rem] md:items-center md:gap-16">
        <div>
          <Logo large />
          <p className="mt-5 max-w-[30ch] text-xl leading-snug text-ink-2">
            Voice agents that call every enquiry in their own language and follow up on WhatsApp.
          </p>
        </div>
        <form onSubmit={(event) => void submit(event)} className="rounded-card border border-rule bg-paper p-6 sm:p-8">
          <h1 className="text-lg font-semibold text-ink">Sign in to ReachLoop</h1>
          {notice && (
            <Notice tone="amber" className="mt-4">
              {notice}
            </Notice>
          )}
          <Field
            label="API key"
            htmlFor="api-key"
            className="mt-4"
            hint="Your workspace key (rl_…) from your admin decides what you can see and do. Platform admins sign in with their platform key (rlp_…)."
          >
            <Input
              id="api-key"
              type="password"
              autoComplete="off"
              spellCheck={false}
              placeholder="rl_…"
              value={key}
              onChange={(e) => setKey(e.target.value)}
              required
              autoFocus
            />
          </Field>
          <Checkbox
            className="mt-4"
            checked={remember}
            onChange={(e) => setRemember(e.target.checked)}
            label="Stay signed in on this device"
            hint="Otherwise the key is forgotten when you close this tab. Do not use on a shared computer."
          />
          {error ? <ErrorBox error={error} title="Could not sign in" className="mt-4" /> : null}
          <Button
            type="submit"
            variant="primary"
            className="mt-6 w-full"
            loading={busy}
            icon={<KeyRound className="size-4" />}
          >
            Sign in
          </Button>
        </form>
      </div>
    </div>
  );
}
