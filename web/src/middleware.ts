import { NextResponse, type NextRequest } from "next/server";

import { log } from "@/lib/logger";
import { resolveRequestId } from "@/lib/request-id";

export function middleware(request: NextRequest) {
  const requestId = resolveRequestId(request.headers.get("x-request-id"));

  const headers = new Headers(request.headers);
  headers.set("x-request-id", requestId);

  log("info", "request received", {
    request_id: requestId,
    method: request.method,
    path: request.nextUrl.pathname,
  });

  const response = NextResponse.next({ request: { headers } });
  response.headers.set("x-request-id", requestId);
  return response;
}

export const config = {
  // Skip static assets and the health probe (called every few seconds).
  matcher: ["/((?!_next/static|_next/image|favicon.ico|healthz).*)"],
};
