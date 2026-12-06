import { afterEach, describe, expect, it } from "vitest";

import { buildLogLine } from "./logger";
import { resolveRequestId } from "./request-id";

describe("buildLogLine", () => {
  afterEach(() => {
    delete process.env.ENVIRONMENT;
  });

  it("emits one JSON object with the core fields and request_id", () => {
    process.env.ENVIRONMENT = "staging";
    const parsed = JSON.parse(buildLogLine("info", "hello", { request_id: "r-1" }));
    expect(parsed).toMatchObject({
      level: "info",
      message: "hello",
      service: "web",
      environment: "staging",
      request_id: "r-1",
    });
    expect(typeof parsed.timestamp).toBe("string");
  });

  it("does not let caller fields overwrite core fields", () => {
    const parsed = JSON.parse(buildLogLine("info", "hello", { level: "fake", service: "x" }));
    expect(parsed.level).toBe("info");
    expect(parsed.service).toBe("web");
  });
});

describe("resolveRequestId", () => {
  it("keeps a valid incoming id", () => {
    expect(resolveRequestId("abc-123")).toBe("abc-123");
  });

  it("replaces missing or malformed ids", () => {
    expect(resolveRequestId(null)).toMatch(/^[0-9a-f-]{36}$/);
    expect(resolveRequestId("bad id!")).not.toBe("bad id!");
  });
});
