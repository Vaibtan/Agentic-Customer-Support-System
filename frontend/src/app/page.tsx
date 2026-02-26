import Link from "next/link";

export default function HomePage() {
  return (
    <main className="card" style={{ padding: "1.25rem" }}>
      <h1 style={{ marginTop: 0 }}>Agentic Customer Support</h1>
      <p style={{ color: "var(--muted)" }}>
        Use the chat surface for run execution and the dashboard for conversation/run visibility.
      </p>
      <div style={{ display: "flex", gap: "0.75rem" }}>
        <Link href="/chat" className="badge">
          Open Chat
        </Link>
        <Link href="/dashboard" className="badge" style={{ background: "var(--accent)" }}>
          Open Dashboard
        </Link>
      </div>
    </main>
  );
}
