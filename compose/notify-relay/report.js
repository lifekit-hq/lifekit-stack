/**
 * Report the relay's own errors to the shared error tracker (Bugsink), with names and
 * places only (docs/runbook.md, "Error tracker and its door"; platform contract item
 * `errors`, docs/platform-contract.md). The Python services share
 * compose/errors-report/errors_report.py; this is its Node twin, with the same rule:
 * an event keeps the exception's type, its stack frames and the release, and drops the
 * message (a value), the request, the user, breadcrumbs and every other context.
 *
 * Off unless ERRORS_DSN is set. The SDK is imported only then, so the tests and a
 * relay with no DSN never load it.
 */

export const DSN_ENV = "ERRORS_DSN";
export const RELEASE_ENV = "ERRORS_RELEASE";
const KEPT_CONTEXTS = ["runtime", "os"];
const KEPT_FRAME_KEYS = ["filename", "abs_path", "function", "module", "lineno", "colno", "in_app"];

export class SelfTestError extends Error {
  constructor() {
    super("deliberate test exception");
    this.name = "SelfTestError";
  }
}

export function scrub(event) {
  for (const key of ["request", "user", "breadcrumbs", "extra", "tags", "message", "modules"]) {
    delete event[key];
  }
  event.contexts = Object.fromEntries(
    Object.entries(event.contexts ?? {}).filter(([k]) => KEPT_CONTEXTS.includes(k)),
  );
  if (event.logentry) event.logentry = { message: event.logentry.message ?? "" };
  for (const exc of event.exception?.values ?? []) {
    exc.value = "";
    const frames = exc.stacktrace?.frames ?? [];
    exc.stacktrace = {
      frames: frames.map((f) =>
        Object.fromEntries(KEPT_FRAME_KEYS.filter((k) => k in f).map((k) => [k, f[k]])),
      ),
    };
  }
  return event;
}

/**
 * Start reporting as `service`. Resolves to `{ onError, selfTest, flush }`, or to
 * `undefined` when no DSN is set. `sentry` is the SDK module (the tests pass a stand-in
 * only to read what init was given; the real one is imported otherwise).
 */
export async function initReporter(
  service,
  { dsn = process.env[DSN_ENV], release = process.env[RELEASE_ENV], sentry } = {},
) {
  if (!dsn) return undefined;
  const Sentry = sentry ?? (await import("@sentry/node"));
  Sentry.init({
    dsn,
    release: release || undefined,
    environment: "production",
    serverName: service,
    sendDefaultPii: false,
    maxBreadcrumbs: 0,
    sendClientReports: false,
    tracesSampleRate: 0,
    // No framework or http hooks: the relay reports what its request handler did not
    // catch (onError) and what ends the process.
    defaultIntegrations: false,
    integrations: [Sentry.onUncaughtExceptionIntegration(), Sentry.onUnhandledRejectionIntegration()],
    beforeSend: scrub,
  });
  return {
    onError: (err) => Sentry.captureException(err),
    flush: () => Sentry.flush(5000),
    async selfTest() {
      Sentry.withScope((scope) => {
        scope.setFingerprint(["errors-selftest", service]);
        Sentry.captureException(new SelfTestError());
      });
      await Sentry.flush(5000);
    },
  };
}
