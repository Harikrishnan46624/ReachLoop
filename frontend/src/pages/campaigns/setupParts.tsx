// Pieces shared by the campaign setup sections: draft state per section and the save mutation.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, Trash2 } from "lucide-react";
import { useState, type ReactNode } from "react";
import { ApiError } from "../../api/client";
import { api } from "../../api/endpoints";
import { keys } from "../../api/queries";
import type { CampaignDetail, CampaignSpec } from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import { Button, Card, CardBody, CardHeader, Textarea } from "../../components/ui";

/** Local form state for one section. It follows the saved draft until the person edits it. */
export function useDraftState<T>(source: T) {
  const sourceJson = JSON.stringify(source);
  const [value, setValue] = useState<T>(source);
  const [dirty, setDirty] = useState(false);
  const [seen, setSeen] = useState(sourceJson);
  if (sourceJson !== seen) {
    setSeen(sourceJson);
    if (!dirty) setValue(source);
  }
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
  return (
    <Card className="scroll-mt-6">
      <div id={id} />
      <CardHeader title={title} description={description} />
      <CardBody className="space-y-4">
        {children}
        {error ? (
          <div>
            <ErrorBox error={error} title={stale ? "Someone else changed this draft" : "The draft was not saved"} />
            {stale && (
              <Button
                size="sm"
                className="mt-2"
                onClick={() => queryClient.invalidateQueries({ queryKey: keys.campaign(campaignId) })}
              >
                Load the latest draft
              </Button>
            )}
          </div>
        ) : null}
      </CardBody>
      {onSave && !readOnly && (
        <div className="flex items-center justify-end gap-2 border-t border-slate-100 bg-slate-50 px-5 py-3">
          {dirty && <span className="mr-auto text-xs text-amber-700">Unsaved changes</span>}
          <Button size="sm" variant="ghost" onClick={onReset} disabled={!dirty || saving}>
            Discard
          </Button>
          <Button size="sm" variant="primary" onClick={onSave} disabled={!dirty} loading={saving}>
            Save
          </Button>
        </div>
      )}
    </Card>
  );
}

/** An editable list of sentences, e.g. script questions or guardrails. */
export function ListEditor({
  items,
  onChange,
  addLabel,
  placeholder,
  disabled,
  maxLength = 2000,
}: {
  items: string[];
  onChange: (items: string[]) => void;
  addLabel: string;
  placeholder?: string;
  disabled?: boolean;
  maxLength?: number;
}) {
  return (
    <div className="space-y-2">
      {items.map((item, i) => (
        <div key={i} className="flex items-start gap-2">
          <span className="mt-2 w-5 shrink-0 text-right text-xs text-slate-400 tabular-nums">{i + 1}.</span>
          <Textarea
            value={item}
            rows={2}
            maxLength={maxLength}
            disabled={disabled}
            placeholder={placeholder}
            onChange={(e) => onChange(items.map((x, j) => (j === i ? e.target.value : x)))}
            className="min-h-0"
          />
          {!disabled && (
            <Button
              size="sm"
              variant="ghost"
              aria-label="Remove"
              icon={<Trash2 className="size-3.5" />}
              onClick={() => onChange(items.filter((_, j) => j !== i))}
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
