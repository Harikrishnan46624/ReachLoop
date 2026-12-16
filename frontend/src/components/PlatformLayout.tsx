// The platform admin's frame: the same shell as a workspace, with the platform's own sidebar.
// A "Platform" tag next to the logo keeps it obvious which side of the wall the admin is on.

import { Building2, LayoutDashboard, LogOut, Power, ScrollText, ShieldCheck } from "lucide-react";
import { usePlatformMe, usePlatformOverview } from "../api/platform";
import { useSession } from "../auth/session";
import { AppShell, NavItem, SidebarButton } from "./Layout";
import { Logo } from "./Logo";
import { Badge } from "./ui";

function PlatformSidebar({ onNavigate }: { onNavigate?: () => void }) {
  const { signOut } = useSession();
  const me = usePlatformMe();
  const overview = usePlatformOverview();
  const paused = overview.data && (overview.data.controls.calls_paused || overview.data.controls.whatsapp_paused);
  const item = { onNavigate };

  return (
    <div className="flex h-full flex-col">
      <div className="flex h-16 items-center gap-2 px-5">
        <Logo />
        <Badge tone="violet">Platform</Badge>
      </div>
      <nav className="flex-1 space-y-0.5 px-3 pt-2" aria-label="Platform">
        <NavItem to="/platform" icon={<LayoutDashboard />} label="Overview" {...item} />
        <NavItem to="/platform/workspaces" icon={<Building2 />} label="Workspaces" {...item} />
        <NavItem
          to="/platform/controls"
          icon={<Power />}
          label={paused ? "Controls (paused)" : "Controls & health"}
          {...item}
        />
        <NavItem to="/platform/admins" icon={<ShieldCheck />} label="Platform admins" {...item} />
        <NavItem to="/platform/audit" icon={<ScrollText />} label="Platform log" {...item} />
      </nav>
      <div className="flex items-end justify-between gap-3 border-t border-rule px-5 py-4">
        <div className="min-w-0">
          <div className="truncate text-sm font-medium text-ink">{me.data?.name ?? "…"}</div>
          <div className="text-xs text-muted">Platform admin</div>
        </div>
        <SidebarButton onClick={() => signOut()}>
          <LogOut className="size-3.5" aria-hidden /> Sign out
        </SidebarButton>
      </div>
    </div>
  );
}

export function PlatformLayout() {
  return <AppShell sidebar={PlatformSidebar} />;
}
