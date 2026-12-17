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
  ShieldAlert,
  Users,
  X,
} from "lucide-react";
import { useEffect, useId, useRef, useState, type ComponentType, type ReactNode } from "react";
import { NavLink, Outlet, ScrollRestoration, useLocation, useNavigate, useNavigation } from "react-router";
import { useReviewQueue, useTasks, useWorkspace } from "../api/queries";
import { useSession } from "../auth/session";
import { cn } from "../lib/cn";
import { formatRelative, formatTime } from "../lib/format";
import { useNow } from "../lib/hooks";
import { Logo } from "./Logo";
import { UnsavedChangesGuard } from "./unsaved";

export function NavItem({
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
      end={to === "/" || to === "/platform"}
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
        <span className="min-w-5 rounded-tag px-1.5 py-0.5 text-center text-xs leading-4 font-medium text-ink-2 tabular-nums">
          {count > 99 ? "99+" : count}
          <span className="sr-only"> waiting</span>
        </span>
      )}
    </NavLink>
  );
}

/** A labelled run of destinations in the sidebar. */
export function NavGroup({ label, children }: { label?: string; children: ReactNode }) {
  const id = useId();
  return (
    <div role="group" aria-labelledby={label ? id : undefined} className="space-y-0.5 pt-5 first:pt-0">
      {label && (
        <div id={id} className="px-3 pb-1.5 text-xs font-medium text-muted">
          {label}
        </div>
      )}
      {children}
    </div>
  );
}

/** The signed-in workspace or admin at the foot of the sidebar: an initial, the name, a line below. */
export function SidebarAccount({ name, detail, action }: { name?: string; detail: ReactNode; action: ReactNode }) {
  return (
    <div className="flex items-center gap-3 border-t border-rule px-4 py-3.5">
      <span
        className="grid size-8 shrink-0 place-items-center rounded-control bg-accent-soft text-sm font-semibold text-accent-strong"
        aria-hidden
      >
        {name ? name.trim().charAt(0).toUpperCase() : ""}
      </span>
      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium text-ink">{name ?? "…"}</div>
        <div className="truncate text-xs text-muted">{detail}</div>
      </div>
      {action}
    </div>
  );
}

function Sidebar({ onNavigate }: { onNavigate?: () => void }) {
  const { signOut, support, leaveWorkspace } = useSession();
  const navigate = useNavigate();
  const workspace = useWorkspace();
  const review = useReviewQueue();
  const tasks = useTasks("open");
  const item = { onNavigate };

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-16 items-center px-5">
        <Logo />
      </div>
      <nav className="flex-1 overflow-y-auto px-3 pt-2 pb-4" aria-label="Main">
        <NavGroup>
          <NavItem to="/" icon={<LayoutDashboard />} label="Overview" {...item} />
        </NavGroup>
        <NavGroup label="Follow-up">
          <NavItem to="/review" icon={<ClipboardCheck />} label="Review queue" count={review.data?.length} {...item} />
          <NavItem to="/tasks" icon={<ListTodo />} label="Tasks" count={tasks.data?.length} {...item} />
        </NavGroup>
        <NavGroup label="Outreach">
          <NavItem to="/campaigns" icon={<Megaphone />} label="Campaigns" {...item} />
          <NavItem to="/people" icon={<Users />} label="People" {...item} />
          <NavItem to="/calls" icon={<PhoneCall />} label="Calls" {...item} />
          <NavItem to="/visits" icon={<CalendarDays />} label="Visits" {...item} />
        </NavGroup>
        <NavGroup label="Workspace">
          <NavItem to="/knowledge" icon={<BookOpen />} label="Knowledge" {...item} />
          <NavItem to="/insights" icon={<ChartNoAxesColumn />} label="Insights" {...item} />
          <NavItem to="/settings" icon={<Settings />} label="Settings" {...item} />
        </NavGroup>
      </nav>
      <SidebarAccount
        name={workspace.data?.name}
        detail={workspace.data ? <span className="capitalize">{workspace.data.plan} plan</span> : ""}
        action={
          <SidebarButton
            label={support ? "Leave the workspace" : "Sign out"}
            onClick={() => {
              if (!support) return signOut();
              const workspaceId = support.workspaceId;
              void leaveWorkspace().then(() => navigate(`/platform/workspaces/${workspaceId}`));
            }}
          >
            <LogOut aria-hidden />
          </SidebarButton>
        }
      />
    </div>
  );
}

/** An icon button at the foot of the sidebar; its label is read out and shown on hover. */
export function SidebarButton({
  onClick,
  label,
  children,
}: {
  onClick: () => void;
  label: string;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      title={label}
      className="relative -mr-1 inline-flex size-9 shrink-0 items-center justify-center rounded-control text-ink-2 transition-colors duration-(--dur-micro) before:absolute before:-inset-1 before:content-[''] hover:bg-paper-3 hover:text-ink active:bg-paper-3 [&>svg]:size-4"
    >
      {children}
    </button>
  );
}

/** Shown on every workspace screen while a platform admin is inside a workspace. */
function SupportBanner() {
  const { support, leaveWorkspace } = useSession();
  const navigate = useNavigate();
  useNow(30_000);
  if (!support) return null;
  return (
    <div
      role="status"
      className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 border-b border-warning/30 bg-warning-soft px-4 py-2 text-sm text-ink lg:pl-64"
    >
      <span>
        <ShieldAlert className="mr-1.5 inline size-4 align-[-3px] text-warning" aria-hidden />
        <strong className="font-semibold">Support access</strong> to {support.workspaceName}, as its owner. Everything
        you do is in its log. Ends {formatRelative(support.expiresAt)} ({formatTime(support.expiresAt)}).
      </span>
      <button
        type="button"
        onClick={() => void leaveWorkspace().then(() => navigate(`/platform/workspaces/${support.workspaceId}`))}
        className="font-medium text-accent-strong underline-offset-4 hover:underline"
      >
        End and return to the platform
      </button>
    </div>
  );
}

/** The sidebar as a modal drawer on small screens: Esc closes it and the page behind is inert. */
function MobileNav({ open, onClose, children }: { open: boolean; onClose: () => void; children: ReactNode }) {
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
      className="drawer m-0 h-full max-h-none w-64 max-w-[85%] border-r border-rule bg-paper-2 p-0 lg:hidden"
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
          {children}
        </div>
      )}
    </dialog>
  );
}

export function Layout() {
  return <AppShell banner={<SupportBanner />} sidebar={Sidebar} />;
}

/** The frame every signed-in screen shares: skip link, sidebar (a drawer on small screens), content. */
export function AppShell({
  sidebar: Side,
  banner,
}: {
  sidebar: ComponentType<{ onNavigate?: () => void }>;
  banner?: ReactNode;
}) {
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
      {banner}
      <div className="min-h-screen lg:flex">
        <aside className="hidden w-60 shrink-0 border-r border-rule bg-paper-2 lg:fixed lg:inset-y-0 lg:block">
          <Side />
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
        <MobileNav open={open} onClose={() => setOpen(false)}>
          <Side onNavigate={() => setOpen(false)} />
        </MobileNav>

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
