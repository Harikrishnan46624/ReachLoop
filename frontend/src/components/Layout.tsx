import {
  BookOpen,
  CalendarDays,
  ClipboardCheck,
  LayoutDashboard,
  ListTodo,
  LogOut,
  Megaphone,
  Menu,
  Settings,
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
          "flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors",
          isActive ? "bg-brand-50 text-brand-800" : "text-slate-600 hover:bg-slate-100 hover:text-slate-900",
        )
      }
    >
      <span className="[&>svg]:size-4.5" aria-hidden>
        {icon}
      </span>
      <span className="flex-1">{label}</span>
      {count !== undefined && count > 0 && (
        <span className="rounded-full bg-brand-700 px-1.5 py-0.5 text-[11px] leading-none font-semibold text-white tabular-nums">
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
      <div className="flex items-center gap-2 px-5 py-5">
        <Logo />
      </div>
      <nav className="flex-1 space-y-0.5 px-3" aria-label="Main">
        <NavItem to="/" icon={<LayoutDashboard />} label="Overview" {...item} />
        <NavItem to="/campaigns" icon={<Megaphone />} label="Campaigns" {...item} />
        <NavItem to="/review" icon={<ClipboardCheck />} label="Review queue" count={review.data?.length} {...item} />
        <NavItem to="/tasks" icon={<ListTodo />} label="Tasks" count={tasks.data?.length} {...item} />
        <NavItem to="/knowledge" icon={<BookOpen />} label="Knowledge" {...item} />
        <NavItem to="/visits" icon={<CalendarDays />} label="Visits" {...item} />
        <NavItem to="/settings" icon={<Settings />} label="Settings" {...item} />
      </nav>
      <div className="border-t border-slate-200 px-5 py-4">
        <div className="truncate text-sm font-medium text-slate-900">{workspace.data?.name ?? "…"}</div>
        <div className="text-xs text-slate-500 capitalize">{workspace.data ? `${workspace.data.plan} plan` : ""}</div>
        <button
          type="button"
          onClick={() => signOut()}
          className="mt-3 inline-flex items-center gap-1.5 text-xs font-medium text-slate-500 hover:text-slate-900"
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
      className="m-0 h-full max-h-none w-64 max-w-[85vw] bg-white p-0 shadow-xl lg:hidden"
    >
      {open && (
        <div className="relative h-full">
          <button
            type="button"
            onClick={onClose}
            aria-label="Close menu"
            className="absolute top-4 right-3 rounded p-1.5 hover:bg-slate-100"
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
        className="sr-only z-50 rounded-md bg-white px-3 py-2 text-sm font-medium text-brand-800 shadow focus:not-sr-only focus:fixed focus:top-3 focus:left-3"
      >
        Skip to main content
      </a>
      {navigation.state !== "idle" && (
        <div className="fixed inset-x-0 top-0 z-50 h-0.5 animate-pulse bg-brand-600" aria-hidden />
      )}
      <div className="min-h-screen lg:flex">
        <aside className="hidden w-60 shrink-0 border-r border-slate-200 bg-white lg:fixed lg:inset-y-0 lg:block">
          <Sidebar />
        </aside>

        <header className="sticky top-0 z-30 flex items-center justify-between border-b border-slate-200 bg-white px-4 py-3 lg:hidden">
          <Logo />
          <button
            type="button"
            onClick={() => setOpen(true)}
            aria-label="Open menu"
            aria-haspopup="dialog"
            className="rounded p-1.5 hover:bg-slate-100"
          >
            <Menu className="size-5" aria-hidden />
          </button>
        </header>
        <MobileNav open={open} onClose={() => setOpen(false)} />

        <main id="main" ref={main} tabIndex={-1} className="min-w-0 flex-1 outline-none lg:pl-60">
          <div key={location.pathname} className="mx-auto max-w-7xl px-4 py-8 sm:px-6 lg:px-8">
            <Outlet />
          </div>
        </main>
      </div>
      {/* Keyed by path: switching a tab or filter keeps the scroll position; Back restores it. */}
      <ScrollRestoration getKey={(entry) => entry.pathname} />
    </UnsavedChangesGuard>
  );
}
