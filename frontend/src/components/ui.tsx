// Shared building blocks. Kept small on purpose: each page composes these with Tailwind classes.

import { Loader2 } from "lucide-react";
import {
  Children,
  createContext,
  isValidElement,
  useContext,
  useEffect,
  useId,
  useRef,
  type ComponentProps,
  type KeyboardEvent,
  type ReactNode,
} from "react";
import { Link, type LinkProps } from "react-router";
import { cn } from "../lib/cn";
import { formatCount } from "../lib/format";
import { useDocumentTitle } from "../lib/hooks";

// --- Buttons --------------------------------------------------------------------------------

type ButtonVariant = "primary" | "secondary" | "danger" | "ghost";

const BUTTON: Record<ButtonVariant, string> = {
  primary: "bg-accent text-accent-ink hover:bg-accent-strong active:bg-accent-strong",
  secondary: "border border-rule bg-paper text-ink hover:border-edge hover:bg-paper-2 active:bg-paper-3",
  danger: "bg-error text-accent-ink hover:bg-error/90 active:bg-error/85",
  ghost: "text-ink-2 hover:bg-paper-3 hover:text-ink active:bg-paper-3",
};

interface ButtonProps extends ComponentProps<"button"> {
  variant?: ButtonVariant;
  size?: "sm" | "md";
  loading?: boolean;
  icon?: ReactNode;
}

export function buttonClass(variant: ButtonVariant = "secondary", size: "sm" | "md" = "md"): string {
  return cn(
    "relative inline-flex items-center justify-center gap-1.5 rounded-control font-medium whitespace-nowrap",
    "transition-[background-color,border-color,color,transform] duration-(--dur-micro) ease-out active:translate-y-px",
    // The hit target reaches 44px whatever the drawn height.
    "before:absolute before:inset-x-0 before:-inset-y-1.5 before:content-['']",
    "disabled:cursor-not-allowed disabled:opacity-55 disabled:active:translate-y-0",
    "[&>svg]:size-4 [&>svg]:shrink-0",
    size === "sm" ? "h-8 px-2.5 text-[13px]" : "h-9.5 px-3.5 text-sm",
    BUTTON[variant],
  );
}

export function Button({
  variant = "secondary",
  size = "md",
  loading,
  icon,
  className,
  children,
  disabled,
  type = "button",
  ...rest
}: ButtonProps) {
  return (
    <button type={type} disabled={disabled || loading} className={cn(buttonClass(variant, size), className)} {...rest}>
      {loading ? <Loader2 className="keep-motion size-4 animate-spin" aria-hidden /> : icon}
      {children}
    </button>
  );
}

/** A link that looks like a button. */
export function LinkButton({
  variant = "secondary",
  size = "md",
  icon,
  className,
  children,
  ...rest
}: LinkProps & { variant?: ButtonVariant; size?: "sm" | "md"; icon?: ReactNode }) {
  return (
    <Link className={cn(buttonClass(variant, size), className)} {...rest}>
      {icon}
      {children}
    </Link>
  );
}

// --- Layout ---------------------------------------------------------------------------------

export function PageHeader({
  title,
  description,
  actions,
  eyebrow,
  documentTitle,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  eyebrow?: ReactNode;
  /** The browser tab's title. Defaults to `title` when that is plain text. */
  documentTitle?: string;
}) {
  useDocumentTitle(documentTitle ?? (typeof title === "string" ? title : null));
  return (
    <header className="mb-8 flex flex-wrap items-end justify-between gap-x-6 gap-y-4">
      <div className="min-w-0">
        {eyebrow && (
          <nav
            aria-label="Breadcrumb"
            className="mb-2 text-sm text-muted [&_a:hover]:text-ink [&_a]:underline-offset-4 [&_a:hover]:underline"
          >
            {eyebrow}
          </nav>
        )}
        <h1 className="text-2xl leading-tight font-semibold tracking-[-0.02em] text-ink">{title}</h1>
        {description && <p className="mt-2 max-w-[68ch] text-[15px] leading-relaxed text-ink-2">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </header>
  );
}

/**
 * A section of a screen: its title and actions sit on the page, its content in one ruled frame.
 * A CardHeader given as the first child is lifted out of the frame.
 */
export function Card({ className, children }: { className?: string; children: ReactNode }) {
  const items = Children.toArray(children);
  const first = items[0];
  const header = isValidElement(first) && first.type === CardHeader ? first : null;
  const body = header ? items.slice(1) : items;
  return (
    <section className={cn("min-w-0", className)}>
      {header}
      {body.length > 0 && <div className="card-frame min-w-0 rounded-card border border-rule bg-paper">{body}</div>}
    </section>
  );
}

export function CardHeader({
  title,
  description,
  actions,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div data-card-header className="mb-3 flex flex-wrap items-end justify-between gap-x-4 gap-y-2">
      <div className="min-w-0">
        <h2 className="text-lg leading-snug font-semibold text-ink">{title}</h2>
        {description && <p className="mt-0.5 max-w-[68ch] text-sm text-muted">{description}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  );
}

export function CardBody({ className, children }: { className?: string; children: ReactNode }) {
  return <div className={cn("px-5 py-4", className)}>{children}</div>;
}

export function Stat({
  label,
  value,
  hint,
  tone,
}: {
  label: ReactNode;
  value: ReactNode;
  hint?: ReactNode;
  tone?: "default" | "good" | "warn" | "bad";
}) {
  const color =
    tone === "good" ? "text-success" : tone === "warn" ? "text-warning" : tone === "bad" ? "text-error" : "text-ink";
  return (
    <div className="min-w-0 py-5 pr-5 pl-5">
      <div className="truncate text-sm text-muted">{label}</div>
      <div className={cn("mt-2 text-3xl leading-none font-semibold tracking-[-0.02em] tabular-nums", color)}>
        {value}
      </div>
      {hint && <div className="mt-2 text-xs text-muted">{hint}</div>}
    </div>
  );
}

/**
 * Sibling figures in one open strip: a hairline above and below, a hairline between, never a box
 * around each. The first figure in each row sits flush with the page edge.
 */
export function StatRow({ className, children }: { className?: string; children: ReactNode }) {
  return (
    <div
      className={cn(
        "grid grid-cols-2 border-y border-rule lg:auto-cols-fr lg:grid-flow-col lg:grid-cols-none",
        "[&>*]:border-rule max-lg:[&>*:nth-child(n+3)]:border-t max-lg:[&>*:nth-child(even)]:border-l",
        "max-lg:[&>*:nth-child(odd)]:pl-0 lg:[&>*+*]:border-l lg:[&>*:first-child]:pl-0",
        className,
      )}
    >
      {children}
    </div>
  );
}

// --- Badges ---------------------------------------------------------------------------------

export type Tone = "gray" | "green" | "amber" | "red" | "blue" | "teal" | "violet";

const TONES: Record<Tone, string> = {
  gray: "bg-paper-3 text-ink-2",
  green: "bg-success-soft text-success",
  amber: "bg-warning-soft text-warning",
  red: "bg-error-soft text-error",
  blue: "bg-info-soft text-info",
  teal: "bg-accent-soft text-accent-strong",
  violet: "bg-note-soft text-note",
};

export function Badge({
  tone = "gray",
  children,
  className,
}: {
  tone?: Tone;
  children: ReactNode;
  className?: string;
}) {
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-tag px-1.5 py-0.5 text-xs leading-4 font-medium whitespace-nowrap",
        TONES[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

const STATUS_TONES: Record<string, Tone> = {
  draft: "gray",
  published: "blue",
  running: "green",
  paused: "amber",
  completed: "teal",
  stopped: "gray",
  archived: "gray",
  approved: "green",
  pending: "amber",
  rejected: "red",
  retired: "gray",
  active: "green",
  suspended: "red",
  disabled: "gray",
  open: "amber",
  acknowledged: "blue",
  done: "green",
  cancelled: "gray",
  valid: "green",
  needs_review: "amber",
  reviewed: "violet",
  booked: "blue",
  attended: "green",
  no_show: "red",
  closed: "gray",
  uploaded: "amber",
  committed: "green",
};

export function StatusBadge({ status, label }: { status: string; label?: string }) {
  const text = label ?? status.replace(/_/g, " ");
  return <Badge tone={STATUS_TONES[status] ?? "gray"}>{text.charAt(0).toUpperCase() + text.slice(1)}</Badge>;
}

// --- Forms ----------------------------------------------------------------------------------

/** Ties a field's hint and error to its control, for screen readers. */
const FieldContext = createContext<{ describedBy?: string; invalid: boolean } | null>(null);

export function Field({
  label,
  hint,
  error,
  children,
  htmlFor,
  className,
}: {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  children: ReactNode;
  htmlFor?: string;
  className?: string;
}) {
  const generated = useId();
  const messageId = `${htmlFor ?? generated}-message`;
  const message = error || hint;
  return (
    <div className={className}>
      <label htmlFor={htmlFor} className="mb-1.5 block text-sm font-medium text-ink">
        {label}
      </label>
      <FieldContext value={{ describedBy: message ? messageId : undefined, invalid: Boolean(error) }}>
        {children}
      </FieldContext>
      {error ? (
        <p id={messageId} className="mt-1.5 text-xs text-error">
          {error}
        </p>
      ) : (
        hint && (
          <p id={messageId} className="mt-1.5 text-xs text-muted">
            {hint}
          </p>
        )
      )}
    </div>
  );
}

/** The ARIA attributes a control inside a Field takes, unless the caller set its own. */
function useFieldAria(props: {
  "aria-describedby"?: string;
  "aria-invalid"?: ComponentProps<"input">["aria-invalid"];
}) {
  const field = useContext(FieldContext);
  return {
    "aria-describedby": props["aria-describedby"] ?? field?.describedBy,
    "aria-invalid": props["aria-invalid"] ?? (field?.invalid || undefined),
  };
}

export function Input({ className, ...rest }: ComponentProps<"input">) {
  const aria = useFieldAria(rest);
  return <input className={cn("input", className)} {...rest} {...aria} />;
}

export function Select({ className, children, ...rest }: ComponentProps<"select">) {
  const aria = useFieldAria(rest);
  return (
    <select className={cn("input pr-8", className)} {...rest} {...aria}>
      {children}
    </select>
  );
}

export function Textarea({ className, ...rest }: ComponentProps<"textarea">) {
  const aria = useFieldAria(rest);
  return <textarea className={cn("input min-h-20", className)} {...rest} {...aria} />;
}

export function Checkbox({
  label,
  hint,
  className,
  ...rest
}: ComponentProps<"input"> & { label: ReactNode; hint?: ReactNode }) {
  const generated = useId();
  const id = rest.id ?? generated;
  return (
    <div className={cn("flex items-start gap-2", className)}>
      <input
        id={id}
        type="checkbox"
        className="mt-0.5 size-4 shrink-0 cursor-pointer accent-accent disabled:cursor-not-allowed"
        {...rest}
      />
      <label htmlFor={id} className="text-sm text-ink">
        {label}
        {hint && <span className="mt-0.5 block text-xs text-muted">{hint}</span>}
      </label>
    </div>
  );
}

// --- Feedback -------------------------------------------------------------------------------

/** A region that is loading: quiet bars in the rough shape of rows, and the label for screen readers. */
export function Spinner({ label = "Loading" }: { label?: string }) {
  return (
    <div className="space-y-3 px-5 py-6" role="status">
      <span className="sr-only">{label}…</span>
      {["w-full", "w-5/6", "w-3/5"].map((width) => (
        <div key={width} className={cn("h-3 rounded-tag bg-paper-3 motion-safe:animate-pulse", width)} aria-hidden />
      ))}
    </div>
  );
}

export function EmptyState({
  icon,
  title,
  children,
  action,
}: {
  icon?: ReactNode;
  title: ReactNode;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-start px-5 py-10">
      {icon && (
        <div className="mb-4 grid size-10 place-items-center rounded-pill bg-paper-3 text-ink-2 [&>svg]:size-5">
          {icon}
        </div>
      )}
      <h3 className="text-base font-semibold text-ink">{title}</h3>
      {children && <div className="mt-1 max-w-[60ch] text-sm text-ink-2">{children}</div>}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

export function Notice({
  tone = "blue",
  title,
  children,
  className,
}: {
  tone?: "blue" | "amber" | "red" | "green";
  title?: ReactNode;
  children?: ReactNode;
  className?: string;
}) {
  // A tinted well, no border: the title carries the tone, the body stays in ink.
  const styles = {
    blue: "bg-info-soft [&>.notice-title]:text-info",
    amber: "bg-warning-soft [&>.notice-title]:text-warning",
    red: "bg-error-soft [&>.notice-title]:text-error",
    green: "bg-success-soft [&>.notice-title]:text-success",
  }[tone];
  return (
    <div className={cn("rounded-control px-4 py-3 text-sm text-ink", styles, className)}>
      {title && <div className="notice-title font-semibold">{title}</div>}
      {children && <div className={title ? "mt-1 text-ink-2" : undefined}>{children}</div>}
    </div>
  );
}

/** Says a list stopped at the API's limit, so nobody mistakes the first page for everything. */
export function ListLimitNotice({ shown, limit, what }: { shown: number; limit: number; what: string }) {
  if (shown < limit) return null;
  return (
    <Notice tone="amber" className="mb-4">
      Showing the first {formatCount(limit)} {what}. There may be more: work through these first, or narrow the view.
    </Notice>
  );
}

// --- Dialog ---------------------------------------------------------------------------------

export function Dialog({
  open,
  onClose,
  title,
  children,
  footer,
  wide,
}: {
  open: boolean;
  onClose: () => void;
  title: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  wide?: boolean;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);
  return (
    <dialog
      ref={ref}
      aria-labelledby={titleId}
      onClose={onClose}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      className={cn(
        "dialog m-auto w-[calc(100%-2rem)] rounded-card bg-paper p-0 text-ink shadow-[0_16px_40px_-12px_var(--color-scrim)]",
        wide ? "max-w-3xl" : "max-w-lg",
      )}
    >
      {open && (
        <>
          <div className="border-b border-rule px-5 py-4">
            <h2 id={titleId} className="text-base font-semibold text-ink">
              {title}
            </h2>
          </div>
          <div className="max-h-[70dvh] overflow-y-auto px-5 py-4 text-sm text-ink-2">{children}</div>
          {footer && <div className="flex justify-end gap-2 border-t border-rule bg-paper-2 px-5 py-3">{footer}</div>}
        </>
      )}
    </dialog>
  );
}

/** Confirmation before an action that cannot be undone or that starts real-world effects. */
export function ConfirmDialog({
  open,
  title,
  children,
  confirmLabel,
  danger,
  loading,
  onConfirm,
  onCancel,
}: {
  open: boolean;
  title: ReactNode;
  children: ReactNode;
  confirmLabel: string;
  danger?: boolean;
  loading?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  return (
    <Dialog
      open={open}
      onClose={onCancel}
      title={title}
      footer={
        <>
          <Button onClick={onCancel} disabled={loading}>
            Cancel
          </Button>
          <Button variant={danger ? "danger" : "primary"} onClick={onConfirm} loading={loading}>
            {confirmLabel}
          </Button>
        </>
      }
    >
      {children}
    </Dialog>
  );
}

// --- Tabs -----------------------------------------------------------------------------------

/**
 * A tab list and the active tab's panel. Arrow keys, Home and End move between tabs; only the
 * active tab is in the Tab order, and Tab from it moves into the panel.
 */
export function Tabs<T extends string>({
  tabs,
  value,
  onChange,
  label,
  children,
}: {
  tabs: { key: T; label: ReactNode }[];
  value: T;
  onChange: (key: T) => void;
  /** What the tabs switch between, for screen readers. */
  label: string;
  /** The active tab's content. */
  children: ReactNode;
}) {
  const base = useId();
  const tabId = (key: T) => `${base}-tab-${key}`;
  const listRef = useRef<HTMLDivElement>(null);

  function onKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
    const index = tabs.findIndex((tab) => tab.key === value);
    const last = tabs.length - 1;
    const next =
      event.key === "ArrowRight"
        ? index === last
          ? 0
          : index + 1
        : event.key === "ArrowLeft"
          ? index === 0
            ? last
            : index - 1
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? last
              : null;
    const target = next === null ? undefined : tabs[next];
    if (!target) return;
    event.preventDefault();
    onChange(target.key);
    listRef.current?.querySelector<HTMLElement>(`#${CSS.escape(tabId(target.key))}`)?.focus();
  }

  return (
    <>
      <div className="mb-6 border-b border-rule">
        <div ref={listRef} role="tablist" aria-label={label} className="-mb-px flex gap-1 overflow-x-auto">
          {tabs.map((tab) => {
            const selected = tab.key === value;
            return (
              <button
                key={tab.key}
                id={tabId(tab.key)}
                role="tab"
                type="button"
                aria-selected={selected}
                aria-controls={`${base}-panel`}
                tabIndex={selected ? 0 : -1}
                onClick={() => onChange(tab.key)}
                onKeyDown={onKeyDown}
                className={cn(
                  "relative -mb-px h-10 border-b-2 px-3 text-sm font-medium whitespace-nowrap",
                  "transition-[color,border-color] duration-(--dur-micro) ease-out active:text-ink",
                  selected
                    ? "border-accent text-ink"
                    : "border-transparent text-muted hover:border-rule hover:text-ink",
                )}
              >
                {tab.label}
              </button>
            );
          })}
        </div>
      </div>
      <div id={`${base}-panel`} role="tabpanel" aria-labelledby={tabId(value)}>
        {children}
      </div>
    </>
  );
}
