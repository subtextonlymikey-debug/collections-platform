// Runs once when the Next.js server starts. Connects server-side error tracking to Sentry.
import * as Sentry from "@sentry/nextjs";

export async function register() {
  const dsn = process.env.WEB_SENTRY_DSN;
  if (!dsn) return; // Allowed locally; staging/production deployments must set it.

  if (process.env.NEXT_RUNTIME === "nodejs") {
    Sentry.init({
      dsn,
      environment: process.env.ENVIRONMENT,
      release: process.env.RELEASE_VERSION,
      tracesSampleRate: 0,
      sendDefaultPii: false,
    });
  }
}

export const onRequestError = Sentry.captureRequestError;
