import { EmptyState, LinkButton } from "../components/ui";

export function NotFound() {
  return (
    <EmptyState title="Page not found" action={<LinkButton to="/">Back to the overview</LinkButton>}>
      The link may be old, or the item belongs to another workspace.
    </EmptyState>
  );
}
