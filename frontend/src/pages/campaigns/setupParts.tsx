// Pieces shared by the campaign setup sections: draft state per section and the save mutation.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { ApiError } from "../../api/client";
import { api } from "../../api/endpoints";
import { keys } from "../../api/queries";
import type { CampaignDetail, CampaignSpec } from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import { useUnsavedChanges } from "../../components/unsaved";
import { Button, Textarea } from "../../components/ui";

/** Lets the section rail show which sections hold unsaved edits. */
export const SectionDirtyContext = createContext<((id: string, dirty: boolean) => void) | null>(null);

/**
 * Local form state for one section. It follows the saved draft until the person edits it, and
 * while it has unsaved edits, leaving the screen asks first.
 */
export function useDraftState<T>(source: T) {
  const sourceJson = JSON.stringify(source);
  const [value, setValue] = useState<T>(source);
  const [dirty, setDirty] = useState(false);
  const [seen, setSeen] = useState(sourceJson);
  if (sourceJson !== seen) {
    setSeen(sourceJson);
    if (!dirty) setValue(source);
  }
  useUnsavedChanges(dirty);
  return {
    value,
    dirty,
    set: (next: T | ((current: T) => T)) => {
      setValue(next);
      setDirty(true);
    },
    reset: () => {
      setValue(JSON.parse(sourceJson) as T);
      setDirty(false);
    },
    /** After a save: drop the local copy and follow the saved draft again, as the server normalised it. */
    saved: () => {
      setDirty(false);
      setSeen("");
    },
  };
}

/** Save top-level parts of the draft, guarded by the revision the person was editing. */
export function useSaveDraft(campaign: CampaignDetail) {
  const queryClient = useQueryClient();
  const toast = useToast();
  return useMutation({
    mutationFn: (changes: Partial<CampaignSpec>) => api.updateDraft(campaign.id, campaign.draft_revision, changes),
    onSuccess: (updated) => {
      queryClient.setQueryData(keys.campaign(campaign.id), updated);
      queryClient.invalidateQueries({ queryKey: keys.campaigns });
      queryClient.invalidateQueries({ queryKey: keys.eligibility(campaign.id) });
      toast(`Draft saved (revision ${updated.draft_revision}).`);
    },
  });
}

export function SetupSection({
  id,
  title,
  description,
  children,
  dirty,
  saving,
  error,
  onSave,
  onReset,
  readOnly,
  campaignId,
}: {
  id: string;
  title: string;
  description?: ReactNode;
  children: ReactNode;
  dirty?: boolean;
  saving?: boolean;
  error?: unknown;
  onSave?: () => void;
  onReset?: () => void;
  readOnly?: boolean;
  campaignId: string;
}) {
  const queryClient = useQueryClient();
  const stale = error instanceof ApiError && error.code === "stale_revision";
  const markDirty = useContext(SectionDirtyContext);
  useEffect(() => {
    if (!markDirty) return;
    markDirty(id, Boolean(dirty));
    return () => markDirty(id, false);
  }, [markDirty, id, dirty]);
  const headingId = `${id}-heading`;
  return (
    <section aria-labelledby={headingId} className="min-w-0">
      <div id={id} className="scroll-mt-6" />
      <header className="mb-6 border-b border-rule pb-4">
        <h2 id={headingId} className="text-section font-semibold text-ink">
          {title}
        </h2>
        {description && <p className="mt-1 max-w-[68ch] text-sm text-muted">{description}</p>}
      </header>
      <div className="space-y-6">
        {children}
        {error ? (
          <div>
            <ErrorBox error={error} title={stale ? "Someone else changed this draft" : "The draft was not saved"} />
            {stale && (
              <Button
                size="sm"
                className="mt-2"
                onClick={() => void queryClient.invalidateQueries({ queryKey: keys.campaign(campaignId) })}
              >
                Load the latest draft
              </Button>
            )}
          </div>
        ) : null}
      </div>
      {onSave && !readOnly && (
        // Sticks to the bottom of the screen while the section scrolls, so Save is always in reach.
        <div className="sticky bottom-0 z-10 mt-8 flex items-center justify-end gap-2 border-t border-rule bg-paper py-3">
          {dirty && <span className="mr-auto text-sm font-medium text-warning">Unsaved changes</span>}
          <Button variant="ghost" onClick={onReset} disabled={!dirty || saving}>
            Discard
          </Button>
          <Button variant="primary" onClick={onSave} disabled={!dirty} loading={saving}>
            Save
          </Button>
        </div>
      )}
    </section>
  );
}

/** A titled group of fields inside a section, set off by a hairline. */
export function SetupGroup({
  title,
  aside,
  hint,
  children,
}: {
  title?: ReactNode;
  /** Shown at the right of the title, e.g. a badge. */
  aside?: ReactNode;
  hint?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className="border-t border-rule pt-6 first:border-t-0 first:pt-0">
      {title && (
        <div className="mb-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-title font-semibold text-ink">{title}</h3>
            {aside}
          </div>
          {hint && <p className="mt-0.5 max-w-[68ch] text-sm text-muted">{hint}</p>}
        </div>
      )}
      <div className="space-y-4">{children}</div>
    </div>
  );
}

/** Row keys that stay with their row when another row is removed, so focus and caret stay put. */
function useRowKeys(length: number) {
  const [rows, setRows] = useState(() => ({ next: length, keys: Array.from({ length }, (_, i) => i) }));
  let rowKeys = rows.keys;
  if (rowKeys.length !== length) {
    // Rows were added, or the list was replaced from outside (discard, reload): extend or trim.
    let { next } = rows;
    rowKeys = rowKeys.slice(0, length);
    while (rowKeys.length < length) rowKeys.push(next++);
    setRows({ next, keys: rowKeys });
  }
  const remove = (index: number) => setRows((current) => ({ ...current, keys: current.keys.toSpliced(index, 1) }));
  return { keys: rowKeys, remove };
}

/** An editable list of sentences, e.g. script questions or guardrails. */
export function ListEditor({
  items,
  onChange,
  addLabel,
  itemLabel,
  placeholder,
  disabled,
  maxLength = 2000,
}: {
  items: string[];
  onChange: (items: string[]) => void;
  addLabel: string;
  /** What one row is, for screen readers: "Step" reads as "Step 2". */
  itemLabel: string;
  placeholder?: string;
  disabled?: boolean;
  maxLength?: number;
}) {
  const rows = useRowKeys(items.length);

  return (
    <div className="space-y-2">
      {items.map((item, i) => (
        <div key={rows.keys[i] ?? i} className="flex items-start gap-2">
          <span className="mt-2 w-5 shrink-0 text-right text-xs text-muted tabular-nums">{i + 1}.</span>
          <Textarea
            value={item}
            rows={2}
            maxLength={maxLength}
            disabled={disabled}
            placeholder={placeholder}
            aria-label={`${itemLabel} ${i + 1}`}
            onChange={(e) => onChange(items.map((x, j) => (j === i ? e.target.value : x)))}
            className="min-h-0"
          />
          {!disabled && (
            <Button
              size="sm"
              variant="ghost"
              aria-label={`Remove ${itemLabel.toLowerCase()} ${i + 1}`}
              icon={<Trash2 className="size-3.5" aria-hidden />}
              onClick={() => {
                rows.remove(i);
                onChange(items.filter((_, j) => j !== i));
              }}
            />
          )}
        </div>
      ))}
      {!disabled && (
        <Button size="sm" variant="ghost" icon={<Plus className="size-3.5" />} onClick={() => onChange([...items, ""])}>
          {addLabel}
        </Button>
      )}
    </div>
  );
}

/** "1440" → "1 day", "90" → "1 h 30 min". */
export function formatMinutes(minutes: number): string {
  const abs = Math.abs(minutes);
  if (abs === 0) return "0 min";
  if (abs % 1440 === 0) return `${abs / 1440} day${abs === 1440 ? "" : "s"}`;
  const h = Math.floor(abs / 60);
  const m = abs % 60;
  if (!h) return `${m} min`;
  return m ? `${h} h ${m} min` : `${h} h`;
}
