export function Logo({ large }: { large?: boolean }) {
  return (
    <span className="inline-flex items-center gap-2">
      <svg viewBox="0 0 32 32" className={large ? "size-10" : "size-7"} aria-hidden>
        <rect width="32" height="32" rx="8" fill="#0f766e" />
        <path d="M9 21a7 7 0 1 1 7 7" fill="none" stroke="#fff" strokeWidth="3" strokeLinecap="round" />
        <circle cx="16" cy="14" r="3" fill="#fff" />
      </svg>
      <span className={large ? "text-2xl font-semibold tracking-tight" : "text-lg font-semibold tracking-tight"}>
        ReachLoop
      </span>
    </span>
  );
}
