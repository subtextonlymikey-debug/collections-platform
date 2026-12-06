import type { ReactNode } from "react";

import { SentryClient } from "@/components/SentryClient";

export const metadata = { title: "Platform" };

// Read runtime environment variables on every request instead of freezing them at build time.
export const dynamic = "force-dynamic";

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body style={{ fontFamily: "system-ui, sans-serif", margin: "2rem" }}>
        <SentryClient
          dsn={process.env.WEB_SENTRY_DSN}
          environment={process.env.ENVIRONMENT}
          release={process.env.RELEASE_VERSION}
        />
        {children}
      </body>
    </html>
  );
}
