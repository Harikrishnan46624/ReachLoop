import { Plus, Trash2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Link } from "react-router";
import { useCallerIds, useKnowledgeSets, usePlatformCallerId, useWorkspace } from "../../api/queries";
import type {
  CallingRules,
  CampaignDetail,
  CampaignSpec,
  FieldCondition,
  FirstTouch,
  FirstTouchMode,
  LanguageCode,
  Persona,
  PlaybookRule,
  PlaybookStep,
  Weekday,
} from "../../api/types";
import { Badge, Button, Checkbox, Field, Input, Notice, Select, StatusBadge, Textarea } from "../../components/ui";
import { cn } from "../../lib/cn";
import { humanize, trimSeconds } from "../../lib/format";
import { LANGUAGE_CODES, LANGUAGES, SECTORS, WEEKDAYS, languageName } from "../../lib/labels";
import { formatMinutes, ListEditor, SetupSection, useDraftState, useSaveDraft } from "./setupParts";

const SECTIONS = [
  { id: "basics", label: "Basics" },
  { id: "agent", label: "Agent and languages" },
  { id: "script", label: "Goal and script" },
  { id: "links", label: "Caller IDs and knowledge" },
  { id: "calling", label: "Calling rules" },
  { id: "first-touch", label: "WhatsApp first and A/B test" },
  { id: "outcomes", label: "Outcomes and follow-ups" },
  { id: "advanced", label: "Advanced" },
];

interface SectionProps {
  campaign: CampaignDetail;
  spec: CampaignSpec;
  readOnly: boolean;
}

// --- Basics ---------------------------------------------------------------------------------

function Basics({ campaign, spec, readOnly }: SectionProps) {
  const draft = useDraftState({
    institution_name: spec.institution_name,
    campaign_type: spec.campaign_type,
    sector: spec.sector,
  });
  const save = useSaveDraft(campaign);
  const workspace = useWorkspace();
  const v = draft.value;
  return (
    <SetupSection
      id="basics"
      title="Basics"
      campaignId={campaign.id}
      dirty={draft.dirty}
      saving={save.isPending}
      error={save.error}
      readOnly={readOnly}
      onReset={() => {
        save.reset();
        draft.reset();
      }}
      onSave={() => save.mutate({ ...v, institution_name: v.institution_name.trim() }, { onSuccess: draft.saved })}
    >
      <Field
        label="Institution name"
        htmlFor="institution-name"
        hint="The agent introduces itself as calling from this name. Required to publish."
      >
        <Input
          id="institution-name"
          value={v.institution_name}
          maxLength={200}
          disabled={readOnly}
          placeholder="Greenfield Academy"
          onChange={(e) => draft.set({ ...v, institution_name: e.target.value })}
        />
      </Field>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field
          label="Campaign type"
          htmlFor="campaign-type"
          hint={
            campaign.current_version
              ? "Fixed once published."
              : "Promotional calls dial from 140-series numbers and respect DND. Service calls use 1600-series and are only for regulated entities."
          }
        >
          <Select
            id="campaign-type"
            value={v.campaign_type}
            disabled={readOnly || Boolean(campaign.current_version)}
            onChange={(e) => draft.set({ ...v, campaign_type: e.target.value as CampaignSpec["campaign_type"] })}
          >
            <option value="promotional">Promotional</option>
            <option value="service" disabled={workspace.data && !workspace.data.regulated_entity}>
              Service{workspace.data && !workspace.data.regulated_entity ? " (regulated entities only)" : ""}
            </option>
          </Select>
        </Field>
        <Field label="Sector" htmlFor="sector" hint="Used for DND category blocking.">
          <Select
            id="sector"
            value={v.sector}
            disabled={readOnly}
            onChange={(e) => draft.set({ ...v, sector: e.target.value })}
          >
            {SECTORS.map((s) => (
              <option key={s} value={s}>
                {humanize(s)}
              </option>
            ))}
          </Select>
        </Field>
      </div>
    </SetupSection>
  );
}

// --- Agent and languages --------------------------------------------------------------------

const SAMPLE = {
  persona_name: "",
  institution_name: "",
  contact_name: "Priya Nair",
  subject_name: "Aarav",
};

function fillOpening(line: string, values: Record<string, string>): string {
  return line.replace(/\{([a-z_]+)\}/g, (match, key: string) => values[key] || match);
}

function Agent({ campaign, spec, readOnly }: SectionProps) {
  const draft = useDraftState({
    persona: spec.persona,
    opening: spec.disclosure.opening,
    unnamed: spec.disclosure.opening_without_contact_name ?? {},
  });
  const save = useSaveDraft(campaign);
  const { persona, opening, unnamed } = draft.value;
  // A list may leave the contact's name out, so the agent needs a line that does not use it.
  const nameOptional = !spec.contact_fields.some((f) => f.key === "contact_name" && f.required);

  const setPersona = (next: Partial<Persona>) => draft.set((d) => ({ ...d, persona: { ...d.persona, ...next } }));

  function toggleLanguage(code: LanguageCode, on: boolean) {
    draft.set((d) => {
      const languages = on ? [...d.persona.languages, code] : d.persona.languages.filter((l) => l !== code);
      const voices = { ...d.persona.voices };
      if (on && !voices[code])
        voices[code] = `${d.persona.name.toLowerCase().replace(/\W+/g, "_") || "agent"}_${code.slice(0, 2)}`;
      const defaultLanguage = languages.includes(d.persona.default_language)
        ? d.persona.default_language
        : (languages[0] ?? d.persona.default_language);
      return { ...d, persona: { ...d.persona, languages, voices, default_language: defaultLanguage } };
    });
  }

  function submit() {
    const voices: Persona["voices"] = {};
    const openings: CampaignSpec["disclosure"]["opening"] = {};
    const withoutName: CampaignSpec["disclosure"]["opening"] = {};
    for (const code of persona.languages) {
      voices[code] = persona.voices[code]?.trim() ?? "";
      openings[code] = opening[code]?.trim() ?? "";
      // An empty line is left out, so the server names the language that still needs one.
      const line = unnamed[code]?.trim();
      if (line) withoutName[code] = line;
    }
    save.mutate(
      {
        persona: { ...persona, name: persona.name.trim(), voices },
        disclosure: { opening: openings, opening_without_contact_name: withoutName },
      },
      { onSuccess: draft.saved },
    );
  }

  const sample = {
    ...SAMPLE,
    persona_name: persona.name,
    institution_name: spec.institution_name || "your institution",
  };

  return (
    <SetupSection
      id="agent"
      title="Agent and languages"
      description="The opening line is spoken word for word, never generated. It must say the caller is a virtual assistant and that the call is recorded."
      campaignId={campaign.id}
      dirty={draft.dirty}
      saving={save.isPending}
      error={save.error}
      readOnly={readOnly}
      onReset={() => {
        save.reset();
        draft.reset();
      }}
      onSave={submit}
    >
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Agent name" htmlFor="persona-name">
          <Input
            id="persona-name"
            value={persona.name}
            maxLength={200}
            disabled={readOnly}
            onChange={(e) => setPersona({ name: e.target.value })}
          />
        </Field>
        <Field label="Opens in" htmlFor="default-language" hint="Used when the contact has no preferred language.">
          <Select
            id="default-language"
            value={persona.default_language}
            disabled={readOnly}
            onChange={(e) => setPersona({ default_language: e.target.value as LanguageCode })}
          >
            {persona.languages.map((code) => (
              <option key={code} value={code}>
                {languageName(code)}
              </option>
            ))}
          </Select>
        </Field>
      </div>
      <fieldset>
        <legend className="mb-2 text-sm font-medium text-ink-2">Languages the agent speaks (up to 5)</legend>
        <div className="flex flex-wrap gap-2">
          {LANGUAGE_CODES.map((code) => {
            const on = persona.languages.includes(code);
            return (
              <label
                key={code}
                className={cn(
                  "inline-flex h-8 cursor-pointer items-center rounded-control border px-3 text-sm",
                  "has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-offset-2 has-[:focus-visible]:outline-focus",
                  on
                    ? "border-accent bg-accent-soft font-medium text-accent-strong"
                    : "border-rule text-ink-2 hover:border-edge hover:bg-paper-2",
                  (readOnly || (!on && persona.languages.length >= 5) || (on && persona.languages.length === 1)) &&
                    "cursor-not-allowed opacity-60",
                )}
              >
                <input
                  type="checkbox"
                  className="sr-only"
                  checked={on}
                  disabled={
                    readOnly || (!on && persona.languages.length >= 5) || (on && persona.languages.length === 1)
                  }
                  onChange={(e) => toggleLanguage(code, e.target.checked)}
                />
                {LANGUAGES[code]}
              </label>
            );
          })}
        </div>
      </fieldset>
      <div className="space-y-4">
        {persona.languages.map((code) => (
          <div key={code} className="rounded-control border border-rule p-4">
            <div className="mb-3 flex items-center justify-between">
              <span className="text-sm font-semibold text-ink">{languageName(code)}</span>
              {code === persona.default_language && <Badge tone="teal">Opening language</Badge>}
            </div>
            <div className="grid gap-4 md:grid-cols-[12rem_1fr]">
              <Field label="Voice" htmlFor={`voice-${code}`} hint="A name from the voice catalogue.">
                <Input
                  id={`voice-${code}`}
                  value={persona.voices[code] ?? ""}
                  disabled={readOnly}
                  onChange={(e) => setPersona({ voices: { ...persona.voices, [code]: e.target.value } })}
                />
              </Field>
              <Field
                label="Opening line"
                htmlFor={`opening-${code}`}
                hint="Placeholders: {contact_name}, {persona_name}, {institution_name}, {subject_name}."
              >
                <Textarea
                  id={`opening-${code}`}
                  rows={3}
                  maxLength={2000}
                  disabled={readOnly}
                  value={opening[code] ?? ""}
                  onChange={(e) => draft.set((d) => ({ ...d, opening: { ...d.opening, [code]: e.target.value } }))}
                />
              </Field>
            </div>
            {opening[code] && (
              <p className="mt-3 rounded bg-paper-2 px-3 py-2 text-sm text-ink-2 italic">
                “{fillOpening(opening[code] ?? "", sample)}”
              </p>
            )}
            {(nameOptional || unnamed[code]) && (
              <div className="mt-4 grid gap-4 md:grid-cols-[12rem_1fr]">
                <div className="text-xs text-muted md:pt-7">For contacts imported without a name.</div>
                <Field
                  label="Opening line without the contact's name"
                  htmlFor={`opening-unnamed-${code}`}
                  hint="Placeholders: {persona_name}, {institution_name}, {subject_name}."
                >
                  <Textarea
                    id={`opening-unnamed-${code}`}
                    rows={3}
                    maxLength={2000}
                    disabled={readOnly}
                    value={unnamed[code] ?? ""}
                    onChange={(e) => draft.set((d) => ({ ...d, unnamed: { ...d.unnamed, [code]: e.target.value } }))}
                  />
                </Field>
              </div>
            )}
            {unnamed[code] && (
              <p className="mt-3 rounded bg-paper-2 px-3 py-2 text-sm text-ink-2 italic">
                “{fillOpening(unnamed[code] ?? "", sample)}”
              </p>
            )}
          </div>
        ))}
      </div>
    </SetupSection>
  );
}

// --- Goal and script ------------------------------------------------------------------------

function Script({ campaign, spec, readOnly }: SectionProps) {
  const draft = useDraftState({ goal: spec.goal, script: spec.script });
  const save = useSaveDraft(campaign);
  const { goal, script } = draft.value;
  return (
    <SetupSection
      id="script"
      title="Goal and script"
      description="What the agent is trying to achieve, what it should cover, and what it must never do."
      campaignId={campaign.id}
      dirty={draft.dirty}
      saving={save.isPending}
      error={save.error}
      readOnly={readOnly}
      onReset={() => {
        save.reset();
        draft.reset();
      }}
      onSave={() =>
        save.mutate(
          {
            goal: { description: goal.description.trim(), success_definition: goal.success_definition.trim() },
            script: {
              questions: script.questions.map((q) => q.trim()).filter(Boolean),
              guardrails: script.guardrails.map((g) => g.trim()).filter(Boolean),
            },
          },
          { onSuccess: draft.saved },
        )
      }
    >
      <div className="grid gap-4 md:grid-cols-2">
        <Field label="Goal" htmlFor="goal">
          <Textarea
            id="goal"
            rows={3}
            maxLength={2000}
            disabled={readOnly}
            value={goal.description}
            onChange={(e) => draft.set((d) => ({ ...d, goal: { ...d.goal, description: e.target.value } }))}
          />
        </Field>
        <Field label="A call succeeds when" htmlFor="success">
          <Textarea
            id="success"
            rows={3}
            maxLength={2000}
            disabled={readOnly}
            value={goal.success_definition}
            onChange={(e) => draft.set((d) => ({ ...d, goal: { ...d.goal, success_definition: e.target.value } }))}
          />
        </Field>
      </div>
      <div>
        <div className="mb-2 text-sm font-medium text-ink-2">Steps the agent follows</div>
        <ListEditor
          items={script.questions}
          disabled={readOnly}
          addLabel="Add a step"
          itemLabel="Step"
          onChange={(questions) => draft.set((d) => ({ ...d, script: { ...d.script, questions } }))}
        />
      </div>
      <div>
        <div className="mb-2 text-sm font-medium text-ink-2">Guardrails</div>
        <ListEditor
          items={script.guardrails}
          disabled={readOnly}
          addLabel="Add a guardrail"
          itemLabel="Guardrail"
          placeholder="Never quote a fee that is not in the knowledge pack."
          onChange={(guardrails) => draft.set((d) => ({ ...d, script: { ...d.script, guardrails } }))}
        />
      </div>
    </SetupSection>
  );
}

// --- Caller IDs and knowledge ---------------------------------------------------------------

function Links({ campaign, spec, readOnly }: SectionProps) {
  const draft = useDraftState({ knowledge: spec.knowledge, caller_id_ids: spec.caller_id_ids });
  const save = useSaveDraft(campaign);
  const callerIds = useCallerIds();
  const platform = usePlatformCallerId();
  const knowledgeSets = useKnowledgeSets();
  const series = spec.campaign_type === "promotional" ? "140" : "1600";
  const { knowledge, caller_id_ids } = draft.value;
  const platformNumber = platform.data?.number_e164;
  const platformProblems = platform.data
    ? [
        !platform.data.any_series &&
          platform.data.series !== series &&
          (platform.data.series ? `${platform.data.series}-series` : "not 140 or 1600"),
        !platform.data.declared && "not declared",
      ].filter(Boolean)
    : [];
  const chosenSet = knowledgeSets.data?.find((k) => k.id === knowledge.knowledge_set_id);

  return (
    <SetupSection
      id="links"
      title="Caller IDs and knowledge"
      description={`A ${spec.campaign_type} campaign dials from ${series}-series numbers declared with the operator.`}
      campaignId={campaign.id}
      dirty={draft.dirty}
      saving={save.isPending}
      error={save.error}
      readOnly={readOnly}
      onReset={() => {
        save.reset();
        draft.reset();
      }}
      onSave={() => save.mutate({ knowledge, caller_id_ids }, { onSuccess: draft.saved })}
    >
      <fieldset className="space-y-2">
        <legend className="mb-2 text-sm font-medium text-ink-2">Caller IDs</legend>
        {caller_id_ids.length === 0 &&
          (platformNumber ? (
            <Notice tone={platformProblems.length ? "amber" : "blue"}>
              No caller ID of your own is ticked, so calls go out from ReachLoop&apos;s number{" "}
              <span className="font-mono">{platformNumber}</span>
              {platformProblems.length ? ` (${platformProblems.join(", ")})` : ""}. Tick one of yours to call from it
              instead.
            </Notice>
          ) : platform.data ? (
            <Notice tone="amber">
              ReachLoop&apos;s calling number is not set up yet, so tick a caller ID of your own.
            </Notice>
          ) : null)}
        {callerIds.data?.length ? (
          <div className="space-y-2">
            {callerIds.data.map((c) => {
              const problems = [
                c.series !== series && `${c.series}-series`,
                !c.declaration_ref && "not declared",
                c.status !== "active" && c.status,
              ].filter(Boolean);
              return (
                <Checkbox
                  key={c.id}
                  disabled={readOnly}
                  checked={caller_id_ids.includes(c.id)}
                  onChange={(e) =>
                    draft.set((d) => ({
                      ...d,
                      caller_id_ids: e.target.checked
                        ? [...d.caller_id_ids, c.id]
                        : d.caller_id_ids.filter((x) => x !== c.id),
                    }))
                  }
                  label={
                    <span className="inline-flex flex-wrap items-center gap-2">
                      <span className="font-mono">{c.number_e164}</span>
                      <Badge>{c.series}-series</Badge>
                      {problems.length ? (
                        <Badge tone="amber">{problems.join(", ")}</Badge>
                      ) : (
                        <Badge tone="green">Ready</Badge>
                      )}
                    </span>
                  }
                />
              );
            })}
          </div>
        ) : (
          <p className="text-sm text-ink-2">
            You have no caller IDs of your own.{" "}
            <Link to="/settings" className="font-medium underline">
              Register one in Settings
            </Link>{" "}
            to call from your own number.
          </p>
        )}
      </fieldset>
      <Field
        label="Knowledge set"
        htmlFor="knowledge-set"
        hint="The agent answers questions only from this set's approved fact sheet and documents."
      >
        <Select
          id="knowledge-set"
          value={knowledge.knowledge_set_id ?? ""}
          disabled={readOnly}
          onChange={(e) =>
            draft.set((d) => ({ ...d, knowledge: { ...d.knowledge, knowledge_set_id: e.target.value || null } }))
          }
        >
          <option value="">None</option>
          {knowledgeSets.data?.map((k) => (
            <option key={k.id} value={k.id}>
              {k.name}, v{k.version} ({k.status})
            </option>
          ))}
        </Select>
      </Field>
      {chosenSet && chosenSet.status !== "approved" && (
        <Notice tone="amber">
          This set is {chosenSet.status}.{" "}
          <Link to={`/knowledge/${chosenSet.id}`} className="font-medium underline">
            Review and approve it
          </Link>{" "}
          before publishing.
        </Notice>
      )}
    </SetupSection>
  );
}

// --- Calling rules --------------------------------------------------------------------------

function normaliseCalling(c: CallingRules): CallingRules {
  return {
    ...c,
    window_start: trimSeconds(c.window_start),
    window_end: trimSeconds(c.window_end),
    bands: c.bands.map((b) => ({ ...b, start: trimSeconds(b.start), end: trimSeconds(b.end) })),
  };
}

function NumberField({
  id,
  label,
  hint,
  value,
  min,
  max,
  disabled,
  onChange,
}: {
  id: string;
  label: string;
  hint?: string;
  value: number;
  min: number;
  max: number;
  disabled: boolean;
  onChange: (value: number) => void;
}) {
  return (
    <Field label={label} htmlFor={id} hint={hint ?? `${min}–${max}`}>
      <Input
        id={id}
        type="number"
        min={min}
        max={max}
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(Number(e.target.value))}
      />
    </Field>
  );
}

function Calling({ campaign, spec, readOnly }: SectionProps) {
  const source = useMemo(() => normaliseCalling(spec.calling), [spec.calling]);
  const draft = useDraftState(source);
  const save = useSaveDraft(campaign);
  const c = draft.value;
  const set = (next: Partial<CallingRules>) => draft.set((d) => ({ ...d, ...next }));

  return (
    <SetupSection
      id="calling"
      title="Calling rules"
      description="All times are IST. The law allows calls between 09:00 and 21:00; the campaign window can only narrow that."
      campaignId={campaign.id}
      dirty={draft.dirty}
      saving={save.isPending}
      error={save.error}
      readOnly={readOnly}
      onReset={() => {
        save.reset();
        draft.reset();
      }}
      onSave={() => save.mutate({ calling: c }, { onSuccess: draft.saved })}
    >
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <Field label="Calls start from" htmlFor="window-start">
          <Input
            id="window-start"
            type="time"
            min="09:00"
            max="21:00"
            value={c.window_start}
            disabled={readOnly}
            onChange={(e) => set({ window_start: e.target.value })}
          />
        </Field>
        <Field label="Last call ends by" htmlFor="window-end">
          <Input
            id="window-end"
            type="time"
            min="09:00"
            max="21:00"
            value={c.window_end}
            disabled={readOnly}
            onChange={(e) => set({ window_end: e.target.value })}
          />
        </Field>
        <NumberField
          id="max-attempts"
          label="Attempts per contact"
          value={c.max_attempts}
          min={1}
          max={5}
          disabled={readOnly}
          onChange={(max_attempts) => set({ max_attempts })}
        />
        <NumberField
          id="concurrency"
          label="Calls at once"
          value={c.max_concurrent_calls}
          min={1}
          max={100}
          disabled={readOnly}
          onChange={(max_concurrent_calls) => set({ max_concurrent_calls })}
        />
        <NumberField
          id="soft-wrap"
          label="Start wrapping up after (s)"
          value={c.soft_wrap_seconds}
          min={60}
          max={600}
          disabled={readOnly}
          onChange={(soft_wrap_seconds) => set({ soft_wrap_seconds })}
        />
        <NumberField
          id="hard-stop"
          label="Hang up after (s)"
          value={c.hard_stop_seconds}
          min={120}
          max={900}
          disabled={readOnly}
          onChange={(hard_stop_seconds) => set({ hard_stop_seconds })}
        />
        <NumberField
          id="cross-gap"
          label="Rest after another campaign's call (h)"
          hint="So a family is not rung by two campaigns in a day. 0–168."
          value={c.cross_campaign_gap_hours ?? 24}
          min={0}
          max={168}
          disabled={readOnly}
          onChange={(cross_campaign_gap_hours) => set({ cross_campaign_gap_hours })}
        />
        <NumberField
          id="give-up"
          label="Stop after unanswered dials in a row"
          hint="Across all campaigns; a callback request still goes through. 2–20."
          value={c.give_up_after_unanswered ?? 6}
          min={2}
          max={20}
          disabled={readOnly}
          onChange={(give_up_after_unanswered) => set({ give_up_after_unanswered })}
        />
      </div>
      <fieldset>
        <legend className="mb-2 text-sm font-medium text-ink-2">Calling days</legend>
        <div className="flex flex-wrap gap-2">
          {WEEKDAYS.map((day) => {
            const on = c.days.includes(day.key);
            return (
              <label
                key={day.key}
                className={cn(
                  "cursor-pointer rounded-control border px-3 py-1.5 text-sm",
                  on ? "border-accent bg-accent-soft text-accent-strong" : "border-edge text-ink-2",
                  readOnly && "cursor-not-allowed opacity-60",
                )}
              >
                <input
                  type="checkbox"
                  className="sr-only"
                  checked={on}
                  disabled={readOnly}
                  onChange={(e) =>
                    set({
                      days: e.target.checked
                        ? WEEKDAYS.map((w) => w.key).filter((k): k is Weekday => k === day.key || c.days.includes(k))
                        : c.days.filter((d) => d !== day.key),
                    })
                  }
                />
                {day.label}
              </label>
            );
          })}
        </div>
      </fieldset>
      <fieldset>
        <legend className="mb-1 text-sm font-medium text-ink-2">Time bands</legend>
        <p className="mb-2 text-xs text-muted">
          Each retry goes to a band not yet tried, so people are tried at different times of day.
        </p>
        <div className="space-y-2">
          {c.bands.map((band, i) => (
            <div key={i} className="flex flex-wrap items-center gap-2">
              <Input
                aria-label="Band name"
                className="w-36"
                value={band.key}
                disabled={readOnly}
                onChange={(e) => set({ bands: c.bands.map((b, j) => (j === i ? { ...b, key: e.target.value } : b)) })}
              />
              <Input
                aria-label="Band start"
                type="time"
                className="w-32"
                value={band.start}
                disabled={readOnly}
                onChange={(e) => set({ bands: c.bands.map((b, j) => (j === i ? { ...b, start: e.target.value } : b)) })}
              />
              <span className="text-muted">to</span>
              <Input
                aria-label="Band end"
                type="time"
                className="w-32"
                value={band.end}
                disabled={readOnly}
                onChange={(e) => set({ bands: c.bands.map((b, j) => (j === i ? { ...b, end: e.target.value } : b)) })}
              />
              {!readOnly && (
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label="Remove band"
                  icon={<Trash2 className="size-3.5" />}
                  onClick={() => set({ bands: c.bands.filter((_, j) => j !== i) })}
                />
              )}
            </div>
          ))}
          {!readOnly && (
            <Button
              size="sm"
              variant="ghost"
              icon={<Plus className="size-3.5" />}
              onClick={() =>
                set({
                  bands: [...c.bands, { key: `band_${c.bands.length + 1}`, start: c.window_start, end: c.window_end }],
                })
              }
            >
              Add a band
            </Button>
          )}
        </div>
      </fieldset>
    </SetupSection>
  );
}

// --- WhatsApp first, and the A/B test --------------------------------------------------------

function FirstTouchSection({ campaign, spec, readOnly }: SectionProps) {
  const source = useMemo(() => spec.first_touch ?? null, [spec.first_touch]);
  const draft = useDraftState<FirstTouch | null>(source);
  const save = useSaveDraft(campaign);
  const ft = draft.value;
  const templates = spec.whatsapp_templates;
  const set = (next: Partial<FirstTouch>) => draft.set((d) => (d ? { ...d, ...next } : d));
  const experiment = spec.experiment;

  return (
    <SetupSection
      id="first-touch"
      title="WhatsApp first and A/B test"
      description="Open with a WhatsApp message before calling. A reply or a booking on WhatsApp means the call is never made, so you pay for fewer minutes."
      campaignId={campaign.id}
      dirty={draft.dirty}
      saving={save.isPending}
      error={save.error}
      readOnly={readOnly}
      onReset={() => {
        save.reset();
        draft.reset();
      }}
      onSave={() => save.mutate({ first_touch: ft }, { onSuccess: draft.saved })}
    >
      <Checkbox
        checked={ft !== null}
        disabled={readOnly || templates.length === 0}
        onChange={(e) =>
          draft.set(
            e.target.checked
              ? { template: templates[0]?.name ?? "", mode: "call_if_no_reply", wait_minutes: 120 }
              : null,
          )
        }
        label="Send a WhatsApp message first"
      />
      {templates.length === 0 && (
        <p className="text-xs text-muted">Declare a WhatsApp template under Advanced first.</p>
      )}
      {ft && (
        <div className="grid gap-4 sm:grid-cols-3">
          <Field label="Template" htmlFor="ft-template" hint="Meta must approve it before publishing.">
            <Select
              id="ft-template"
              value={ft.template}
              disabled={readOnly}
              onChange={(e) => set({ template: e.target.value })}
            >
              {templates.map((t) => (
                <option key={t.name} value={t.name}>
                  {t.name} ({t.category})
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Then" htmlFor="ft-mode">
            <Select
              id="ft-mode"
              value={ft.mode}
              disabled={readOnly}
              onChange={(e) => set({ mode: e.target.value as FirstTouchMode })}
            >
              <option value="call_if_no_reply">Call the people who do not reply</option>
              <option value="call_only_if_asked">Call only people who tap “call me” (old lists)</option>
            </Select>
          </Field>
          <NumberField
            id="ft-wait"
            label="Wait for a reply (minutes)"
            hint="15–2880. Calls still go out only 09:00–21:00 IST."
            value={ft.wait_minutes}
            min={15}
            max={2880}
            disabled={readOnly || ft.mode === "call_only_if_asked"}
            onChange={(wait_minutes) => set({ wait_minutes })}
          />
        </div>
      )}
      {ft?.mode === "call_only_if_asked" && (
        <Notice tone="blue">
          People with no WhatsApp opt-in are left out. A tap on “call me” counts as asking for the call, so a list past
          its 7-day enquiry period can be reached without breaking the calling rules.
        </Notice>
      )}
      <div className="border-t border-rule pt-4">
        <div className="mb-1 text-sm font-medium text-ink-2">A/B test</div>
        {experiment ? (
          <>
            <p className="mb-2 text-sm text-ink-2">
              “{experiment.name}”: each new contact gets one arm, at random by weight. Results compare the visits booked
              per contact on the Results tab.
            </p>
            <ul className="space-y-1 text-sm">
              {experiment.variants.map((v) => (
                <li key={v.key} className="flex flex-wrap items-center gap-2">
                  <span className="font-medium text-ink">{v.label}</span>
                  <Badge>weight {v.weight}</Badge>
                  {v.opening && Object.keys(v.opening).length > 0 && <Badge>own opening</Badge>}
                  {v.script_note && <span className="text-xs text-muted">{v.script_note}</span>}
                </li>
              ))}
            </ul>
          </>
        ) : (
          <p className="text-sm text-muted">No test running.</p>
        )}
        <p className="mt-2 text-xs text-muted">
          Set the test up under Advanced, part “Experiment”. A new opening line still has to say who is calling, that it
          is an AI assistant and that the call is recorded, and is approved when you publish.
        </p>
      </div>
    </SetupSection>
  );
}

// --- Outcomes and follow-ups (read-only summary) ---------------------------------------------

const SYSTEM_TRIGGERS: Record<string, string> = {
  unreached: "Not reached after the last attempt",
  do_not_call: "Asked not to be called again",
};

function describeStep(step: PlaybookStep): string {
  const what =
    {
      send_whatsapp: `Send the WhatsApp template “${step.template}”`,
      create_task: `Create a counsellor task due within ${formatMinutes(step.task_due_minutes ?? 0)}`,
      retry_call: "Retry the call in another time band",
      recall: "Call again",
      human_review: "Send to a person for review",
      mark_invalid: "Mark the contact as not a lead",
      stop_calling: "Stop calling this contact",
      block_contact: "Block the number on every channel",
    }[step.action] ?? humanize(step.action);
  const when = (step.only_if ?? []).map(describeCondition).join(" and ");
  const only = when ? ` — only if ${when}` : "";
  if (step.anchor === "visit_slot") {
    if (step.offset_minutes < 0) return `${what}, ${formatMinutes(step.offset_minutes)} before the visit${only}`;
    if (step.offset_minutes > 0) return `${what}, ${formatMinutes(step.offset_minutes)} after the visit${only}`;
    return `${what}, at the visit time${only}`;
  }
  const delay = step.offset_minutes > 0 ? `, ${formatMinutes(step.offset_minutes)} after the call` : "";
  return `${what}${delay}${only}`;
}

/** "a visit slot was recorded", "application requested is yes", "questions include fees". */
function describeCondition(condition: FieldCondition): string {
  const field = humanize(condition.field).toLowerCase();
  if (condition.is_set != null) return condition.is_set ? `${field} was recorded` : `no ${field} was recorded`;
  if (condition.includes != null) return `${field} include ${humanize(condition.includes).toLowerCase()}`;
  const value = typeof condition.equals === "boolean" ? (condition.equals ? "yes" : "no") : String(condition.equals);
  return `${field} is ${value}`;
}

function Outcomes({ spec }: { spec: CampaignSpec }) {
  const labelName = (key: string) =>
    spec.outcome.labels.find((l) => l.key === key)?.label ?? SYSTEM_TRIGGERS[key] ?? humanize(key);
  const trigger = (rule: PlaybookRule) =>
    `${labelName(rule.when.outcome)}${rule.when.sub_label ? ` · ${humanize(rule.when.sub_label)}` : ""}`;
  return (
    <div className="space-y-6">
      <div>
        <div className="mb-2 text-sm font-medium text-ink-2">How each call is labelled</div>
        <div className="grid gap-3 md:grid-cols-2">
          {spec.outcome.labels.map((label) => (
            <div key={label.key} className="rounded-control border border-rule p-3">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium text-ink">{label.label}</span>
                {label.sub_labels.map((s) => (
                  <Badge key={s}>{humanize(s)}</Badge>
                ))}
              </div>
              <p className="mt-1 text-sm text-ink-2">{label.description}</p>
              {label.signals.length > 0 && (
                <p className="mt-1 text-xs text-muted">Signals: {label.signals.join(", ")}</p>
              )}
            </div>
          ))}
        </div>
        <p className="mt-2 text-xs text-muted">
          An answer below {Math.round(spec.outcome.confidence_threshold * 100)}% confidence, or without the evidence its
          label needs, waits in the review queue and its follow-ups wait with it.
        </p>
        {spec.outcome.rules.map((rule) => (
          <p key={`${rule.when.outcome}-${rule.when.sub_label}`} className="mt-1 text-xs text-muted">
            Evidence rule: {rule.description}
          </p>
        ))}
      </div>
      <div>
        <div className="mb-2 text-sm font-medium text-ink-2">Follow-up playbook</div>
        <ol className="divide-y divide-rule rounded-control border border-rule">
          {spec.playbook.map((rule) => (
            <li
              key={`${rule.when.outcome}-${rule.when.sub_label}`}
              className="grid gap-1 px-4 py-3 md:grid-cols-[14rem_1fr]"
            >
              <span className="text-sm font-medium text-ink">{trigger(rule)}</span>
              <ul className="space-y-0.5 text-sm text-ink-2">
                {rule.steps.map((step, i) => (
                  <li key={i}>
                    {i + 1}. {describeStep(step)}
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ol>
      </div>
      {spec.whatsapp_templates.length > 0 && (
        <div>
          <div className="mb-2 text-sm font-medium text-ink-2">WhatsApp templates this playbook needs</div>
          <div className="overflow-x-auto">
            <table className="table rounded-control border border-rule">
              <thead>
                <tr>
                  <th>Template</th>
                  <th>Category</th>
                  <th>Language</th>
                  <th>Purpose</th>
                </tr>
              </thead>
              <tbody>
                {spec.whatsapp_templates.map((t) => (
                  <tr key={t.name}>
                    <td className="font-mono text-xs">{t.name}</td>
                    <td>
                      <StatusBadge status={t.category} />
                    </td>
                    <td>{languageName(t.language)}</td>
                    <td className="text-ink-2">{t.purpose}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}

// --- Advanced: edit any part as JSON ---------------------------------------------------------

const JSON_PARTS = [
  "contact_fields",
  "audience",
  "tools",
  "outcome",
  "playbook",
  "whatsapp_templates",
  "knowledge",
  "experiment",
] as const;
type JsonPart = (typeof JSON_PARTS)[number];

function Advanced({ campaign, spec, readOnly }: SectionProps) {
  const [part, setPart] = useState<JsonPart>("contact_fields");
  const source = useMemo(() => JSON.stringify(spec[part], null, 2), [spec, part]);
  const draft = useDraftState(source);
  const save = useSaveDraft(campaign);
  const [parseError, setParseError] = useState<string | null>(null);

  function submit() {
    let parsed: unknown;
    try {
      parsed = JSON.parse(draft.value);
    } catch (error) {
      setParseError(error instanceof Error ? error.message : "Not valid JSON.");
      return;
    }
    setParseError(null);
    save.mutate({ [part]: parsed }, { onSuccess: draft.saved });
  }

  return (
    <SetupSection
      id="advanced"
      title="Advanced"
      description="Edit any part of the campaign as JSON. The server checks the whole campaign before saving and lists every problem."
      campaignId={campaign.id}
      dirty={draft.dirty}
      saving={save.isPending}
      error={parseError ? new Error(parseError) : save.error}
      readOnly={readOnly}
      onReset={() => {
        save.reset();
        setParseError(null);
        draft.reset();
      }}
      onSave={submit}
    >
      <Field label="Part" htmlFor="json-part">
        <Select
          id="json-part"
          value={part}
          disabled={draft.dirty}
          onChange={(e) => {
            save.reset();
            setPart(e.target.value as JsonPart);
          }}
        >
          {JSON_PARTS.map((p) => (
            <option key={p} value={p}>
              {humanize(p)}
            </option>
          ))}
        </Select>
      </Field>
      <Textarea
        aria-label={`${humanize(part)} as JSON`}
        className="min-h-80 font-mono text-xs"
        spellCheck={false}
        value={draft.value}
        disabled={readOnly}
        onChange={(e) => draft.set(e.target.value)}
      />
      {draft.dirty && <p className="text-xs text-muted">Save or discard before switching to another part.</p>}
    </SetupSection>
  );
}

// --- Page -----------------------------------------------------------------------------------

export function CampaignSetup({ campaign }: { campaign: CampaignDetail }) {
  const spec = campaign.draft_spec;
  const readOnly = campaign.status === "completed" || campaign.status === "archived";
  const props = { campaign, spec, readOnly };
  return (
    <div className="grid gap-6 lg:grid-cols-[12rem_1fr]">
      <nav className="hidden lg:block" aria-label="Setup sections">
        <ul className="sticky top-6 space-y-1 text-sm">
          {SECTIONS.map((s) => (
            <li key={s.id}>
              <a href={`#${s.id}`} className="block rounded px-2 py-1 text-ink-2 hover:bg-paper-3 hover:text-ink">
                {s.label}
              </a>
            </li>
          ))}
        </ul>
      </nav>
      <div className="min-w-0 space-y-6">
        {readOnly ? (
          <Notice tone="amber">This campaign is {campaign.status} and can no longer be edited.</Notice>
        ) : campaign.current_version ? (
          <Notice tone="blue">
            You are editing the draft. Calls keep using published version v{campaign.current_version} until you publish
            again.
          </Notice>
        ) : null}
        <Basics {...props} />
        <Agent {...props} />
        <Script {...props} />
        <Links {...props} />
        <Calling {...props} />
        <FirstTouchSection {...props} />
        <SetupSection
          id="outcomes"
          title="Outcomes and follow-ups"
          campaignId={campaign.id}
          description="What the analyser labels each call, and what happens next. Edit them under Advanced."
        >
          <Outcomes spec={spec} />
        </SetupSection>
        <Advanced {...props} />
      </div>
    </div>
  );
}
