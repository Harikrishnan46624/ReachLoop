// The HTTP client. Every request carries the workspace API key as a Bearer token, and every
// failure becomes an ApiError with the server's code, message and per-item details.

export interface Issue {
  /** Where the problem is: a spec location, a row number, or a check code. */
  where?: string;
  message: string;
}

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly issues: Issue[];
  /** The API's X-Request-ID for this request: quoted to support, it finds the request in the logs. */
  requestId?: string;

  constructor(status: number, code: string, message: string, issues: Issue[] = [], requestId?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
    this.issues = issues;
    this.requestId = requestId;
  }
}

/** Turn any of the API's error bodies into an ApiError.
 *
 * The API answers in three shapes: a service error `{"error": {code, message, details}}`, an
 * HTTP error `{"detail": "text"}`, and a request validation error `{"detail": [{loc, msg}]}`.
 */
export function toApiError(status: number, body: unknown): ApiError {
  if (isObject(body) && isObject(body.error)) {
    const { code, message, details } = body.error;
    return new ApiError(
      status,
      typeof code === "string" ? code : `http_${status}`,
      typeof message === "string" ? message : fallbackMessage(status),
      toIssues(details),
    );
  }
  if (isObject(body) && typeof body.detail === "string") {
    return new ApiError(status, `http_${status}`, body.detail);
  }
  if (isObject(body) && Array.isArray(body.detail)) {
    return new ApiError(status, "request_invalid", "Some values are not valid.", toIssues(body.detail));
  }
  return new ApiError(status, `http_${status}`, fallbackMessage(status));
}

function toIssues(details: unknown): Issue[] {
  if (!Array.isArray(details)) return [];
  return details.map((item): Issue => {
    if (typeof item === "string") {
      const split = item.indexOf(": ");
      return split > 0 ? { where: item.slice(0, split), message: item.slice(split + 2) } : { message: item };
    }
    if (!isObject(item)) return { message: String(item) };
    // Pydantic prefixes a validator's own message with "Value error, ".
    const raw = item.message ?? item.msg;
    const message = (typeof raw === "string" ? raw : "Not valid.").replace(/^Value error, /, "");
    if (typeof item.location === "string") return { where: item.location, message };
    if (Array.isArray(item.loc)) {
      const loc = item.loc.filter((part) => part !== "body").join(".");
      return loc ? { where: loc, message } : { message };
    }
    if (typeof item.row === "number") return { where: `Row ${item.row}`, message };
    if (typeof item.code === "string") return { where: item.code, message };
    return { message };
  });
}

function fallbackMessage(status: number): string {
  if (status === 401) return "Your API key was not accepted.";
  if (status === 403) return "Your role cannot do this.";
  if (status === 404) return "Not found.";
  if (status >= 500) return "The server had a problem. Try again in a moment.";
  return `The request failed (${status}).`;
}

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// --- Authentication -------------------------------------------------------------------------

// The workspace key opens the workspace routes; the platform key (rlp_) opens /v1/platform only.
// A platform admin in a support session holds both.
export type KeyKind = "workspace" | "platform";

let apiKey: string | null = null;
let platformKey: string | null = null;
let onUnauthorized: ((kind: KeyKind) => void) | null = null;

export function setApiKey(key: string | null): void {
  apiKey = key;
}

export function setPlatformKey(key: string | null): void {
  platformKey = key;
}

export function setUnauthorizedHandler(handler: ((kind: KeyKind) => void) | null): void {
  onUnauthorized = handler;
}

// --- Requests -------------------------------------------------------------------------------

const TIMEOUT_MS = 30_000;

export interface RequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  form?: FormData;
  query?: Record<string, string | number | boolean | null | undefined>;
  signal?: AbortSignal;
  /** Return the raw text instead of parsing JSON, e.g. for the CSV export. */
  text?: boolean;
  /** Override the 30 s timeout for slow routes such as document parsing and fact-sheet generation. */
  timeoutMs?: number;
  /** Which key signs the request: the workspace's (the default) or the platform admin's. */
  key?: KeyKind;
}

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const kind: KeyKind = options.key ?? "workspace";
  const key = kind === "platform" ? platformKey : apiKey;
  const headers: Record<string, string> = { Accept: "application/json" };
  if (key) headers.Authorization = `Bearer ${key}`;
  let body: BodyInit | undefined;
  if (options.form) {
    body = options.form;
  } else if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body);
  }

  const timeout = AbortSignal.timeout(options.timeoutMs ?? TIMEOUT_MS);
  const signal = options.signal ? AbortSignal.any([options.signal, timeout]) : timeout;

  let response: Response;
  try {
    response = await fetch(withQuery(path, options.query), {
      method: options.method ?? "GET",
      headers,
      body,
      signal,
    });
  } catch (error) {
    if (options.signal?.aborted) throw error;
    if (timeout.aborted) throw new ApiError(0, "timeout", "The server took too long to answer.");
    throw new ApiError(0, "network", "Could not reach the ReachLoop API. Is it running?");
  }

  if (response.status === 401 && key) onUnauthorized?.(kind);
  if (!response.ok) {
    let parsed: unknown = null;
    try {
      parsed = await response.json();
    } catch {
      // A proxy or crash page; fall back to the status text.
    }
    const error = toApiError(response.status, parsed);
    error.requestId = response.headers.get("x-request-id") ?? undefined;
    throw error;
  }
  if (response.status === 204) return undefined as T;
  if (options.text) return (await response.text()) as T;
  return (await response.json()) as T;
}

function withQuery(path: string, query: RequestOptions["query"]): string {
  if (!query) return path;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value !== null && value !== undefined && value !== "") params.set(key, String(value));
  }
  const encoded = params.toString();
  return encoded ? `${path}?${encoded}` : path;
}
