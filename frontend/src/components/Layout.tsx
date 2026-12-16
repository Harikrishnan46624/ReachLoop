import {
  ChartNoAxesColumn,
  BookOpen,
  CalendarDays,
  ClipboardCheck,
  LayoutDashboard,
  ListTodo,
  LogOut,
  Megaphone,
  Menu,
  PhoneCall,
  Settings,
  Users,
  X,
} from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { NavLink, Outlet, ScrollRestoration, useLocation, useNavigation } from "react-router";
import { useReviewQueue, useTasks, useWorkspace } from "../api/queries";
import { useSession } from "../auth/session";
import { cn } from "../lib/cn";
import { Logo } from "./Logo";
import { UnsavedChangesGuard } from "./unsaved";

function NavItem({
  to,
  icon,
  label,
  count,
  onNavigate,
}: {
  to: string;
  icon: ReactNode;
  label: string;
  count?: number;
  onNavigate?: () => void;
}) {
  return (
    <NavLink
      to={to}
      end={to === "/"}
      onClick={onNavigate}
      className={({ isActive }) =>
        cn(
          "flex h-9 items-center gap-3 rounded-control px-3 text-sm",
          "transition-[background-color,color] duration-(--dur-micro) ease-out",
          isActive
            ? "bg-accent-soft font-medium text-accent-strong"
            : "text-ink-2 hover:bg-paper-3 hover:text-ink active:bg-paper-3",
        )
      }
    >
      <span className="[&>svg]:size-4 [&>svg]:stroke-[1.75]" aria-hidden>
        {icon}
      </span>
      <span className="flex-1">{label}</span>
      {count !== undefined && count > 0 && (
        <span className="min-w-5 rounded-tag bg-paper px-1.5 py-0.5 text-center text-xs leading-4 font-medium text-ink tabular-nums ring-1 ring-rule ring-inset">
          {count > 99 ? "99+" : count}
          <span className="sr-only"> waiting</span>
        </span>
      )}
    </NavLink>
  );
}

function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const { signOut } = useSession();
  const workspace = useWorkspace();
  const review = useReviewQueue();
  const tasks = useTasks("open");
  const item = { onNavigate };

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-16 items-center px-5">
        <Logo />
      </div>
      <nav className="flex-1 space-y-0.5 px-3 pt-2" aria-label="Main">
        <NavItem to="/" icon={<LayoutDashboard />} label="Overview" {...item} />
        <NavItem to="/campaigns" icon={<Megaphone />} label="Campaigns" {...item} />
        <NavItem to="/people" icon={<Users />} label="People" {...item} />
        <NavItem to="/calls" icon={<PhoneCall />} label="Calls" {...item} />
        <NavItem to="/review" icon={<ClipboardCheck />} label="Review queue" count={review.data?.length} {...item} />
        <NavItem to="/tasks" icon={<ListTodo />} label="Tasks" count={tasks.data?.length} {...item} />
        <NavItem to="/knowledge" icon={<BookOpen />} label="Knowledge" {...item} />
        <NavItem to="/visits" icon={<CalendarDays />} label="Visits" {...item} />
        <NavItem to="/insights" icon={<ChartNoAxesColumn />} label="Insights" {...item} />
        <NavItem to="/settings" icon={<Settings />} label="Settings" {...item} />
      </nav>
      <div className="flex items-end justify-between gap-3 border-t border-rule px-5 py-4">
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-ink">{workspace.data?.name ?? "…"}</div>
          <div className="text-xs text-muted capitalize">{workspace.data ? `${workspace.data.plan} plan` : ""}</div>
        </div>
        <button
          type="button"
          onClick={() => signOut()}
          className="relative -mr-2 inline-flex h-8 shrink-0 items-center gap-1.5 rounded-control px-2 text-xs font-medium text-ink-2 transition-colors duration-(--dur-micro) before:absolute before:inset-x-0 before:-inset-y-1.5 before:content-[''] hover:bg-paper-3 hover:text-ink active:bg-paper-3"
        >
          <LogOut className="size-3.5" aria-hidden /> Sign out
        </button>
      </div>
    </div>
  );
}

/** The sidebar as a modal drawer on small screens: Esc closes it and the page behind is inert. */
function MobileNav({ open, onClose }: { open: boolean; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  return (
    // Backdrop clicks are a pointer shortcut; keyboard users close it with Esc or the close button.
    // oxlint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-noninteractive-element-interactions
    <dialog
      ref={ref}
      aria-label="Menu"
      onClose={onClose}
      onCancel={(event) => {
        event.preventDefault();
        onClose();
      }}
      // The content fills the dialog, so a click on the dialog element itself is on the backdrop.
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
      className="m-0 h-full max-h-none w-64 max-w-[85%] border-r border-rule bg-paper-2 p-0 lg:hidden"
    >
      {open && (
        <div className="relative h-full">
          <button
            type="button"
            onClick={onClose}
            aria-label="Close menu"
            className="absolute top-3 right-3 inline-flex size-10 items-center justify-center rounded-control text-ink-2 hover:bg-paper-3 hover:text-ink active:bg-paper-3"
          >
            <X className="size-5" aria-hidden />
          </button>
          <Sidebar onNavigate={onClose} />
        </div>
      )}
    </dialog>
  );
}

export function Layout() {
  const [open, setOpen] = useState(false);
  const location = useLocation();
  const navigation = useNavigation();
  const main = useRef<HTMLElement>(null);

  // After moving to another screen, put keyboard and screen reader focus at the start of its
  // content, as a full page load would. Tab and filter changes on the same screen keep focus.
  const shownPath = useRef(location.pathname);
  useEffect(() => {
    if (shownPath.current === location.pathname) return;
    shownPath.current = location.pathname;
    main.current?.focus({ preventScroll: true });
  }, [location.pathname]);

  return (
    <UnsavedChangesGuard>
      <a
        href="#main"
        className="sr-only z-50 rounded-control border border-rule bg-paper px-3 py-2 text-sm font-medium text-accent-strong focus:not-sr-only focus:fixed focus:top-3 focus:left-3"
      >
        Skip to main content
      </a>
      {navigation.state !== "idle" && (
        <div className="fixed inset-x-0 top-0 z-50 h-0.5 bg-accent motion-safe:animate-pulse" aria-hidden />
      )}
      <div className="min-h-screen lg:flex">
        <aside className="hidden w-60 shrink-0 border-r border-rule bg-paper-2 lg:fixed lg:inset-y-0 lg:block">
          <Sidebar />
        </aside>

        <header className="sticky top-0 z-30 flex h-14 items-center justify-between border-b border-rule bg-paper-2 px-4 lg:hidden">
          <Logo />
          <button
            type="button"
            onClick={() => setOpen(true)}
            aria-label="Open menu"
            aria-haspopup="dialog"
            className="-mr-2 inline-flex size-10 items-center justify-center rounded-control text-ink-2 hover:bg-paper-3 hover:text-ink active:bg-paper-3"
          >
            <Menu className="size-5" aria-hidden />
          </button>
        </header>
        <MobileNav open={open} onClose={() => setOpen(false)} />

        <main id="main" ref={main} tabIndex={-1} className="min-w-0 flex-1 outline-none lg:pl-60">
          <div key={location.pathname} className="mx-auto max-w-7xl px-4 pt-8 pb-16 sm:px-6 lg:px-10 lg:pt-10">
            <Outlet />
          </div>
        </main>
      </div>
      {/* Keyed by path: switching a tab or filter keeps the scroll position; Back restores it. */}
      <ScrollRestoration getKey={(entry) => entry.pathname} />
    </UnsavedChangesGuard>
  );
}
