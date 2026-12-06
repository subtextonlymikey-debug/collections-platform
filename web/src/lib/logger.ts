// Structured JSON logging: one JSON object per line on stdout (same shape as the backend).

export type LogLevel = "debug" | "info" | "warn" | "error";

const ORDER: Record<LogLevel, number> = { debug: 10, info: 20, warn: 30, error: 40 };

function configuredLevel(): LogLevel {
  const raw = (process.env.LOG_LEVEL ?? "info").toLowerCase();
  if (raw === "warning") return "warn";
  return raw in ORDER ? (raw as LogLevel) : "info";
}

export function buildLogLine(
  level: LogLevel,
  message: string,
  fields: Record<string, unknown> = {},
): string {
  return JSON.stringify({
    ...fields,
    timestamp: new Date().toISOString(),
    level,
    message,
    service: "web",
    environment: process.env.ENVIRONMENT ?? "unknown",
    release: process.env.RELEASE_VERSION ?? "dev",
  });
}

export function log(
  level: LogLevel,
  message: string,
  fields: Record<string, unknown> = {},
): void {
  if (ORDER[level] < ORDER[configuredLevel()]) return;
  const line = buildLogLine(level, message, fields);
  if (level === "error") console.error(line);
  else console.log(line);
}
