export const dynamic = "force-dynamic";

// Liveness probe for Docker. (/api/* is reserved for the backend behind the reverse proxy.)
export function GET() {
  return Response.json({ status: "ok", service: "web" });
}
