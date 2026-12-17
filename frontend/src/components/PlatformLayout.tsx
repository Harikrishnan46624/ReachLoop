// The platform admin's frame: the same shell as a workspace, with the platform's own sidebar.
// A "Platform" tag next to the logo keeps it obvious which side of the wall the admin is on.

import { Building2, LayoutDashboard, LogOut, Power, ScrollText, ShieldCheck } from "lucide-react";
import { usePlatformMe, usePlatformOverview } from "../api/platform";
import { useSession } from "../auth/session";
import { AppShell, NavGroup, NavItem, SidebarAccount, SidebarButton } from "./Layout";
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
      <nav className="flex-1 overflow-y-auto px-3 pt-2 pb-4" aria-label="Platform">
        <NavGroup>
          <NavItem to="/platform" icon={<LayoutDashboard />} label="Overview" {...item} />
          <NavItem to="/platform/workspaces" icon={<Building2 />} label="Workspaces" {...item} />
        </NavGroup>
        <NavGroup label="Operations">
          <NavItem
            to="/platform/controls"
            icon={<Power />}
            label={paused ? "Controls (paused)" : "Controls & health"}
            {...item}
          />
          <NavItem to="/platform/admins" icon={<ShieldCheck />} label="Platform admins" {...item} />
          <NavItem to="/platform/audit" icon={<ScrollText />} label="Platform log" {...item} />
        </NavGroup>
      </nav>
      <SidebarAccount
        name={me.data?.name}
        detail="Platform admin"
        action={
          <SidebarButton label="Sign out" onClick={() => signOut()}>
            <LogOut aria-hidden />
          </SidebarButton>
        }
      />
    </div>
  );
}

export function PlatformLayout() {
  return <AppShell sidebar={PlatformSidebar} />;
}
