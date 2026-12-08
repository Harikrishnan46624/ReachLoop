import { Navigate, Route, Routes } from "react-router";
import { useSession } from "./auth/session";
import { Layout } from "./components/Layout";
import { CallDetail } from "./pages/CallDetail";
import { CampaignDetail } from "./pages/campaigns/CampaignDetail";
import { CampaignList } from "./pages/campaigns/CampaignList";
import { KnowledgeDetail } from "./pages/knowledge/KnowledgeDetail";
import { KnowledgeList } from "./pages/knowledge/KnowledgeList";
import { NotFound } from "./pages/NotFound";
import { Overview } from "./pages/Overview";
import { ReviewQueue } from "./pages/ReviewQueue";
import { Settings } from "./pages/Settings";
import { SignIn } from "./pages/SignIn";
import { Tasks } from "./pages/Tasks";
import { Visits } from "./pages/Visits";

export function App() {
  const { apiKey } = useSession();
  if (!apiKey) return <SignIn />;
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<Overview />} />
        <Route path="campaigns" element={<CampaignList />} />
        <Route path="campaigns/:campaignId" element={<CampaignDetail />} />
        <Route path="calls/:callId" element={<CallDetail />} />
        <Route path="review" element={<ReviewQueue />} />
        <Route path="tasks" element={<Tasks />} />
        <Route path="knowledge" element={<KnowledgeList />} />
        <Route path="knowledge/:setId" element={<KnowledgeDetail />} />
        <Route path="visits" element={<Visits />} />
        <Route path="settings" element={<Settings />} />
        <Route path="sign-in" element={<Navigate to="/" replace />} />
        <Route path="*" element={<NotFound />} />
      </Route>
    </Routes>
  );
}
