export function Logo({ large }: { large?: boolean }) {
  return (
    <span className="inline-flex items-center gap-2 text-ink">
      <svg viewBox="0 0 32 32" className={large ? "size-10" : "size-7"} aria-hidden>
        <rect width="32" height="32" rx="8" className="fill-accent" />
        <path d="M9 21a7 7 0 1 1 7 7" fill="none" className="stroke-accent-ink" strokeWidth="3" strokeLinecap="round" />
        <circle cx="16" cy="14" r="3" className="fill-accent-ink" />
      </svg>
      <span
        className={large ? "text-2xl font-semibold tracking-[-0.015em]" : "text-lg font-semibold tracking-[-0.015em]"}
      >
        ReachLoop
      </span>
    </span>
  );
}
