// A secret shown once, when it is made: an API key, a platform key, a webhook signing secret.
// The server keeps only a hash or an encrypted copy, so this is the person's one chance to copy it.

import { Copy } from "lucide-react";
import type { ReactNode } from "react";
import { useToast } from "./feedback";
import { Button, Input, Notice } from "./ui";

export function CopyField({ value, label }: { value: string; label: string }) {
  const toast = useToast();
  return (
    <div className="flex items-center gap-2">
      <Input
        readOnly
        value={value}
        aria-label={label}
        className="font-mono text-xs"
        onFocus={(e) => e.target.select()}
      />
      <Button
        icon={<Copy />}
        onClick={() =>
          void navigator.clipboard.writeText(value).then(
            () => toast(`${label} copied.`),
            () => toast("Copy failed: select the text and copy it yourself."),
          )
        }
      >
        Copy
      </Button>
    </div>
  );
}

export function ShownOnce({ what, value, children }: { what: string; value: string; children?: ReactNode }) {
  return (
    <div className="space-y-3">
      <Notice tone="amber" title={`Copy the ${what} now`}>
        It is shown only this once. Store it in your secret manager or your server's environment: never in a
        spreadsheet, an email, a chat, or code that runs in a browser.
      </Notice>
      <CopyField value={value} label={what.charAt(0).toUpperCase() + what.slice(1)} />
      {children}
    </div>
  );
}
