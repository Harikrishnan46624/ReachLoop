// Asks before leaving a screen with unsaved edits. Forms report their dirty state with
// useUnsavedChanges; the guard, mounted once in the layout, blocks in-app navigation (another
// page, or another tab of the same page) and warns before the browser tab is closed or reloaded.

import { createContext, useCallback, useContext, useEffect, useId, useState, type ReactNode } from "react";
import { useBlocker, type BlockerFunction } from "react-router";
import { ConfirmDialog } from "./ui";

type Mark = (id: string, dirty: boolean) => void;

const UnsavedContext = createContext<Mark | null>(null);

export function UnsavedChangesGuard({ children }: { children: ReactNode }) {
  const [dirtyIds, setDirtyIds] = useState<ReadonlySet<string>>(() => new Set());
  const mark = useCallback<Mark>((id, dirty) => {
    setDirtyIds((current) => {
      if (current.has(id) === dirty) return current;
      const next = new Set(current);
      if (dirty) next.add(id);
      else next.delete(id);
      return next;
    });
  }, []);
  const dirty = dirtyIds.size > 0;

  // Only a move to another page or tab loses the edits; a hash change within the page does not.
  const shouldBlock = useCallback<BlockerFunction>(
    ({ currentLocation, nextLocation }) =>
      dirty && (currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search),
    [dirty],
  );
  const blocker = useBlocker(shouldBlock);

  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => event.preventDefault();
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  return (
    <UnsavedContext value={mark}>
      {children}
      <ConfirmDialog
        open={blocker.state === "blocked"}
        title="Leave without saving?"
        confirmLabel="Leave and discard"
        danger
        onConfirm={() => blocker.proceed?.()}
        onCancel={() => blocker.reset?.()}
      >
        <p>
          {dirtyIds.size === 1 ? "A section has" : `${dirtyIds.size} sections have`} changes that are not saved. If you
          leave now, those changes are lost.
        </p>
      </ConfirmDialog>
    </UnsavedContext>
  );
}

/** Report this form's unsaved state to the guard. Does nothing outside the guard, e.g. in tests. */
export function useUnsavedChanges(dirty: boolean): void {
  const mark = useContext(UnsavedContext);
  const id = useId();
  useEffect(() => {
    if (!mark) return;
    mark(id, dirty);
    return () => mark(id, false);
  }, [mark, id, dirty]);
}
