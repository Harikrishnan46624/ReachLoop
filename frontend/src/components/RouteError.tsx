// What a screen shows when it fails to render, instead of a blank page. Inside the layout the
// sidebar stays usable, so the person can move on to another screen.

import { RefreshCw } from "lucide-react";
import { isRouteErrorResponse, useRouteError } from "react-router";
import { useDocumentTitle } from "../lib/hooks";
import { Button, Card, CardBody, LinkButton } from "./ui";

/** After a deploy, an open tab may ask for a screen's code under a file name that no longer exists. */
function isStaleBuild(error: unknown): boolean {
  return (
    error instanceof Error &&
    /dynamically imported module|Importing a module script failed|Unable to preload CSS/i.test(error.message)
  );
}

export function RouteError() {
  const error = useRouteError();
  const stale = isStaleBuild(error);
  const notFound = isRouteErrorResponse(error) && error.status === 404;
  useDocumentTitle(notFound ? "Page not found" : "Something went wrong");

  const title = stale
    ? "A new version of ReachLoop is available"
    : notFound
      ? "Page not found"
      : "This screen hit a problem";
  const detail = stale
    ? "Reload to get it. Anything you saved is kept."
    : notFound
      ? "The link may be old, or the item belongs to another workspace."
      : "Reload to try again. If it keeps happening, tell your ReachLoop contact what you were doing.";

  return (
    <Card className="mx-auto mt-10 max-w-xl">
      <CardBody className="py-8 text-center">
        <h1 className="text-lg font-semibold text-slate-900">{title}</h1>
        <p className="mt-2 text-sm text-slate-600">{detail}</p>
        {!stale && !notFound && error instanceof Error && (
          <p className="mt-3 font-mono text-xs break-words text-slate-500">{error.message}</p>
        )}
        <div className="mt-6 flex justify-center gap-2">
          <Button variant="primary" icon={<RefreshCw className="size-4" />} onClick={() => window.location.reload()}>
            Reload
          </Button>
          <LinkButton to="/" reloadDocument={stale}>
            Go to the overview
          </LinkButton>
        </div>
      </CardBody>
    </Card>
  );
}
