"use client";

import { useEffect, useState } from "react";

type State = "checking" | "ok" | "unreachable";

/** Calls the backend through the same-origin /api proxy (Caddy) and shows the result. */
export function BackendStatus() {
  const [state, setState] = useState<State>("checking");

  useEffect(() => {
    fetch("/api/health")
      .then((response) => setState(response.ok ? "ok" : "unreachable"))
      .catch(() => setState("unreachable"));
  }, []);

  const label = {
    checking: "checking...",
    ok: "OK",
    unreachable: "unreachable (open the site through Caddy, e.g. http://localhost)",
  }[state];

  return <p>Backend /health: {label}</p>;
}
