// The WhatsApp message library and the details its replies share, shown on the Settings page.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { FileText, Globe, List, MapPin, Reply } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api } from "../api/endpoints";
import { keys, useWhatsappLibrary, useWhatsappProfile } from "../api/queries";
import type { LibraryTemplate, WhatsAppProfile } from "../api/types";
import { humanize } from "../lib/format";
import { ErrorBox, useToast } from "./feedback";
import { Badge, Button, Card, CardBody, CardHeader, Field, Input, Notice, Spinner, StatusBadge } from "./ui";

/** WhatsApp shows three quick replies under a message; the rest sit behind "See all options". */
const SHOWN_BUTTONS = 3;

export function TemplatePreview({ template }: { template: LibraryTemplate }) {
  const shown = template.buttons.slice(0, SHOWN_BUTTONS);
  return (
    <div className="rounded-md bg-[#efeae2] p-3" aria-label={`Preview of ${template.name}`}>
      <div className="max-w-[94%] overflow-hidden rounded-lg rounded-tl-none bg-white text-[13px] text-slate-800 shadow-sm">
        <div className="px-3 pt-2 pb-1.5">
          {template.header && <p className="mb-1 font-semibold">{template.header}</p>}
          <p className="whitespace-pre-line">{template.preview}</p>
          {template.footer && <p className="mt-1.5 text-xs text-slate-400">{template.footer}</p>}
          <p className="mt-0.5 text-right text-[10px] text-slate-400">10:30 am</p>
        </div>
        {shown.map((button) => (
          <div
            key={button.text}
            className="flex items-center justify-center gap-1.5 border-t border-slate-100 py-2 font-medium text-sky-600"
          >
            <Reply className="size-3.5" aria-hidden />
            {button.text}
          </div>
        ))}
        {template.buttons.length > SHOWN_BUTTONS && (
          <div className="flex items-center justify-center gap-1.5 border-t border-slate-100 py-2 font-medium text-sky-600">
            <List className="size-3.5" aria-hidden />
            See all options
          </div>
        )}
      </div>
    </div>
  );
}

function TemplateCard({ template }: { template: LibraryTemplate }) {
  return (
    <article className="flex flex-col rounded-lg border border-slate-200">
      <div className="flex items-start justify-between gap-2 px-3 pt-3">
        <div className="min-w-0">
          <h3 className="font-mono text-xs font-medium text-slate-800">{template.name}</h3>
          <p className="mt-0.5 text-xs text-slate-500">{template.purpose}</p>
        </div>
        <div className="flex shrink-0 flex-col items-end gap-1">
          <Badge tone={template.category === "utility" ? "blue" : "violet"}>{humanize(template.category)}</Badge>
          {template.status ? <StatusBadge status={template.status} /> : <Badge tone="gray">Not recorded</Badge>}
        </div>
      </div>
      <div className="p-3">
        <TemplatePreview template={template} />
      </div>
      {template.buttons.length > 0 && (
        <dl className="mt-auto space-y-1.5 border-t border-slate-100 px-3 py-2.5 text-xs">
          {template.buttons.map((button) => (
            <div key={button.text} className="flex gap-2">
              <dt className="w-32 shrink-0 font-medium text-slate-700">{button.text}</dt>
              <dd className="text-slate-500">{button.does}</dd>
            </div>
          ))}
        </dl>
      )}
    </article>
  );
}

export function MessageLibrary() {
  const library = useWhatsappLibrary();
  if (library.isLoading) return <Spinner />;
  if (library.error) return <ErrorBox error={library.error} />;
  const data = library.data!;
  return (
    <Card>
      <CardHeader
        title="Message library"
        description="Ready-made WhatsApp messages with tap-to-reply buttons. Every tap gets an instant answer: open visit times, the brochure, a map pin or a call back. A template goes out only once WhatsApp has approved it."
      />
      <CardBody className="space-y-5">
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {data.templates.map((template) => (
            <TemplateCard key={`${template.name}:${template.language}`} template={template} />
          ))}
        </div>
        <div>
          <h3 className="text-sm font-semibold text-slate-900">Forms inside WhatsApp</h3>
          <p className="mt-0.5 text-sm text-slate-500">
            Parents fill these in without leaving the chat. Until they are switched on, the same requests are answered
            with lists and buttons.
          </p>
          <ul className="mt-2 space-y-2">
            {data.flows.map((flow) => (
              <li key={flow.name} className="flex items-start justify-between gap-3 text-sm">
                <div>
                  <span className="font-mono text-xs font-medium text-slate-800">{flow.name}</span>
                  <p className="text-slate-500">{flow.purpose}</p>
                </div>
                <Badge tone={data.flows_enabled ? "green" : "gray"}>{data.flows_enabled ? "On" : "Not on yet"}</Badge>
              </li>
            ))}
          </ul>
        </div>
      </CardBody>
    </Card>
  );
}

// --- What replies share ---------------------------------------------------------------------

interface DetailsForm {
  website: string;
  brochure: string;
  campusName: string;
  address: string;
  latitude: string;
  longitude: string;
}

const HTTPS = /^https:\/\/\S{3,}$/;

function toForm(profile: WhatsAppProfile): DetailsForm {
  return {
    website: profile.website_url ?? "",
    brochure: profile.brochure_url ?? "",
    campusName: profile.campus.name ?? "",
    address: profile.campus.address ?? "",
    latitude: profile.campus.latitude?.toString() ?? "",
    longitude: profile.campus.longitude?.toString() ?? "",
  };
}

/** The profile the form describes, or the problem with each field that stops it being saved. */
export function readDetails(form: DetailsForm): { profile?: WhatsAppProfile; errors: Partial<DetailsForm> } {
  const errors: Partial<DetailsForm> = {};
  const url = (value: string, field: "website" | "brochure") => {
    const trimmed = value.trim();
    if (trimmed && !HTTPS.test(trimmed)) errors[field] = "Use a full link that starts with https://";
    return trimmed || null;
  };
  const coordinate = (value: string, field: "latitude" | "longitude", limit: number) => {
    if (!value.trim()) return null;
    const number = Number(value.trim());
    if (!Number.isFinite(number) || Math.abs(number) > limit) errors[field] = `A number between -${limit} and ${limit}`;
    return number;
  };
  const latitude = coordinate(form.latitude, "latitude", 90);
  const longitude = coordinate(form.longitude, "longitude", 180);
  if ((latitude === null) !== (longitude === null)) {
    errors[latitude === null ? "latitude" : "longitude"] = "Give both latitude and longitude, or neither";
  }
  const profile: WhatsAppProfile = {
    website_url: url(form.website, "website"),
    brochure_url: url(form.brochure, "brochure"),
    campus: {
      name: form.campusName.trim() || null,
      address: form.address.trim() || null,
      latitude,
      longitude,
    },
  };
  return Object.keys(errors).length ? { errors } : { profile, errors };
}

function DetailsEditor({ initial }: { initial: WhatsAppProfile }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState<DetailsForm>(() => toForm(initial));
  const [errors, setErrors] = useState<Partial<DetailsForm>>({});
  const save = useMutation({
    mutationFn: api.putWhatsappProfile,
    onSuccess: (saved) => {
      queryClient.setQueryData(keys.whatsappProfile, saved);
      toast("WhatsApp details saved.");
    },
  });
  const set = (field: keyof DetailsForm) => (e: { target: { value: string } }) =>
    setForm((f) => ({ ...f, [field]: e.target.value }));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const { profile, errors: found } = readDetails(form);
    setErrors(found);
    if (profile) save.mutate(profile);
  };
  return (
    <form onSubmit={submit} className="grid gap-4 sm:grid-cols-2" noValidate>
      <Field
        label={
          <span className="inline-flex items-center gap-1.5">
            <Globe className="size-3.5 text-slate-400" aria-hidden /> Website
          </span>
        }
        htmlFor="wa-website"
        hint="Sent as a button when someone asks about courses or fees."
        error={errors.website}
      >
        <Input id="wa-website" value={form.website} onChange={set("website")} placeholder="https://" />
      </Field>
      <Field
        label={
          <span className="inline-flex items-center gap-1.5">
            <FileText className="size-3.5 text-slate-400" aria-hidden /> Brochure (PDF link)
          </span>
        }
        htmlFor="wa-brochure"
        hint="A public link to a PDF. Sent as a document when someone taps Send the brochure."
        error={errors.brochure}
      >
        <Input id="wa-brochure" value={form.brochure} onChange={set("brochure")} placeholder="https://" />
      </Field>
      <Field
        label={
          <span className="inline-flex items-center gap-1.5">
            <MapPin className="size-3.5 text-slate-400" aria-hidden /> Campus name
          </span>
        }
        htmlFor="wa-campus"
      >
        <Input id="wa-campus" value={form.campusName} onChange={set("campusName")} maxLength={100} />
      </Field>
      <Field label="Address" htmlFor="wa-address">
        <Input id="wa-address" value={form.address} onChange={set("address")} maxLength={300} />
      </Field>
      <Field
        label="Latitude"
        htmlFor="wa-lat"
        hint="With the longitude, sent as a map pin when someone taps Get directions. In Google Maps, right-click the campus to copy both."
        error={errors.latitude}
      >
        <Input id="wa-lat" inputMode="decimal" value={form.latitude} onChange={set("latitude")} placeholder="10.0159" />
      </Field>
      <Field label="Longitude" htmlFor="wa-lng" error={errors.longitude}>
        <Input
          id="wa-lng"
          inputMode="decimal"
          value={form.longitude}
          onChange={set("longitude")}
          placeholder="76.3419"
        />
      </Field>
      {save.error ? (
        <div className="sm:col-span-2">
          <ErrorBox error={save.error} title="Not saved" />
        </div>
      ) : null}
      <div className="sm:col-span-2">
        <Button type="submit" variant="primary" loading={save.isPending}>
          Save details
        </Button>
      </div>
    </form>
  );
}

export function WhatsAppDetails() {
  const profile = useWhatsappProfile();
  return (
    <Card>
      <CardHeader
        title="What replies share"
        description="When a parent taps a button, the reply uses these: your website, your brochure and the campus location. Leave any of them empty and a counsellor is asked to follow up instead."
      />
      <CardBody className="space-y-4">
        {profile.isLoading ? (
          <Spinner />
        ) : profile.error ? (
          <ErrorBox error={profile.error} />
        ) : (
          <>
            {!profile.data!.brochure_url && !profile.data!.campus.latitude && (
              <Notice tone="blue">
                Add a brochure link and the campus location to answer most questions instantly.
              </Notice>
            )}
            <DetailsEditor initial={profile.data!} />
          </>
        )}
      </CardBody>
    </Card>
  );
}
