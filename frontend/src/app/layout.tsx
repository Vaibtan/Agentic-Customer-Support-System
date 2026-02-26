import type { Metadata } from "next";
import Link from "next/link";

import "./globals.css";

export const metadata: Metadata = {
  title: "Agentic Customer Support",
  description: "Next.js dashboard and chat for the agentic support pipeline"
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <div className="shell">
          <header className="card" style={{ padding: "1rem", marginBottom: "1rem" }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <div>
                <strong>Agentic Support Console</strong>
                <div style={{ color: "var(--muted)", fontSize: "0.9rem" }}>Phase 1: Chat + Dashboard + BFF</div>
              </div>
              <nav style={{ display: "flex", gap: "1rem" }}>
                <Link href="/chat">Chat</Link>
                <Link href="/dashboard">Dashboard</Link>
              </nav>
            </div>
          </header>
          {children}
        </div>
      </body>
    </html>
  );
}
