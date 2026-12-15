import { EmptyState, LinkButton } from "../components/ui";
import { useDocumentTitle } from "../lib/hooks";

export function NotFound() {
  useDocumentTitle("Page not found");
  return (
    <EmptyState title="Page not found" action={<LinkButton to="/">Back to the overview</LinkButton>}>
      The link may be old, or the item belongs to another workspace.
    </EmptyState>
  );
}
