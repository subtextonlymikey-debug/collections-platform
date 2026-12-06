"use client";

import * as Sentry from "@sentry/nextjs";
import { useEffect } from "react";

type Props = { dsn?: string; environment?: string; release?: string };

/** Starts browser-side error tracking. The DSN is passed from the server at request time. */
export function SentryClient({ dsn, environment, release }: Props) {
  useEffect(() => {
    if (!dsn || Sentry.getClient()) return;
    Sentry.init({ dsn, environment, release, tracesSampleRate: 0, sendDefaultPii: false });
  }, [dsn, environment, release]);
  return null;
}
