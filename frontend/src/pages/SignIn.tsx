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
    <div className="flex min-h-screen items-center justify-center bg-gradient-to-b from-brand-50 to-slate-50 px-4">
      <div className="w-full max-w-md">
        <div className="mb-8 text-center">
          <Logo large />
          <p className="mt-3 text-sm text-slate-600">
            Voice agents that call every enquiry in their own language and follow up on WhatsApp.
          </p>
        </div>
        <form
          onSubmit={(event) => void submit(event)}
          className="rounded-lg border border-slate-200 bg-white p-6 shadow-sm"
        >
          <h1 className="text-lg font-semibold text-slate-900">Sign in to your workspace</h1>
          {notice && (
            <Notice tone="amber" className="mt-4">
              {notice}
            </Notice>
          )}
          <Field
            label="Workspace API key"
            htmlFor="api-key"
            className="mt-4"
            hint="An admin creates keys with the create-api-key command. The key decides what you can see and do."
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
