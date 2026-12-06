import { BackendStatus } from "@/components/BackendStatus";

export default function Home() {
  return (
    <main>
      <h1>Platform</h1>
      <p>Web app is running.</p>
      <p>Environment: {process.env.ENVIRONMENT ?? "unknown"}</p>
      <BackendStatus />
    </main>
  );
}
