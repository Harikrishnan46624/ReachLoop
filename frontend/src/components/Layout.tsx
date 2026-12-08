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
import { useState, type ReactNode } from "react";
import { NavLink, Outlet, useLocation } from "react-router";
import { useReviewQueue, useTasks, useWorkspace } from "../api/queries";
import { useSession } from "../auth/session";
import { cn } from "../lib/cn";
import { Logo } from "./Logo";

function NavItem({ to, icon, label, count }: { to: string; icon: ReactNode; label: string; count?: number }) {
  return (
    <NavLink
      to={to}
      end={to === "/"}
      className={({ isActive }) =>
        cn(
          "flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors",
          isActive ? "bg-brand-50 text-brand-800" : "text-slate-600 hover:bg-slate-100 hover:text-slate-900",
        )
      }
    >
      <span className="[&>svg]:size-4.5">{icon}</span>
      <span className="flex-1">{label}</span>
      {count !== undefined && count > 0 && (
        <span className="rounded-full bg-brand-700 px-1.5 py-0.5 text-[11px] leading-none font-semibold text-white tabular-nums">
          {count > 99 ? "99+" : count}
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

  return (
    <div className="flex h-full flex-col" onClick={(e) => (e.target as HTMLElement).closest("a") && onNavigate?.()}>
      <div className="flex items-center gap-2 px-5 py-5">
        <Logo />
      </div>
      <nav className="flex-1 space-y-0.5 px-3" aria-label="Main">
        <NavItem to="/" icon={<LayoutDashboard />} label="Overview" />
        <NavItem to="/campaigns" icon={<Megaphone />} label="Campaigns" />
        <NavItem to="/review" icon={<ClipboardCheck />} label="Review queue" count={review.data?.length} />
        <NavItem to="/tasks" icon={<ListTodo />} label="Tasks" count={tasks.data?.length} />
        <NavItem to="/knowledge" icon={<BookOpen />} label="Knowledge" />
        <NavItem to="/visits" icon={<CalendarDays />} label="Visits" />
        <NavItem to="/settings" icon={<Settings />} label="Settings" />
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

export function Layout() {
  const [open, setOpen] = useState(false);
  const location = useLocation();

  return (
    <div className="min-h-screen lg:flex">
      <aside className="hidden w-60 shrink-0 border-r border-slate-200 bg-white lg:fixed lg:inset-y-0 lg:block">
        <Sidebar />
      </aside>

      <div className="sticky top-0 z-30 flex items-center justify-between border-b border-slate-200 bg-white px-4 py-3 lg:hidden">
        <Logo />
        <button
          type="button"
          onClick={() => setOpen(true)}
          aria-label="Open menu"
          className="rounded p-1.5 hover:bg-slate-100"
        >
          <Menu className="size-5" />
        </button>
      </div>
      {open && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div className="absolute inset-0 bg-slate-900/40" onClick={() => setOpen(false)} />
          <aside className="absolute inset-y-0 left-0 w-64 bg-white shadow-xl">
            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label="Close menu"
              className="absolute top-4 right-3 rounded p-1.5 hover:bg-slate-100"
            >
              <X className="size-5" />
            </button>
            <Sidebar onNavigate={() => setOpen(false)} />
          </aside>
        </div>
      )}

      <main className="min-w-0 flex-1 lg:pl-60">
        <div key={location.pathname} className="mx-auto max-w-7xl px-4 py-8 sm:px-6 lg:px-8">
          <Outlet />
        </div>
      </main>
    </div>
  );
}
