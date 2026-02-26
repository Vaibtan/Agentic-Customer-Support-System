const BACKEND_BASE_URL = process.env.BACKEND_API_BASE_URL ?? "http://localhost:8000";
const BACKEND_API_KEY = process.env.BACKEND_API_KEY ?? "dev-api-key";

export async function backendFetch(path: string, init?: RequestInit): Promise<Response> {
  const headers = new Headers(init?.headers ?? {});
  headers.set("X-API-Key", BACKEND_API_KEY);
  try {
    return await fetch(`${BACKEND_BASE_URL}${path}`, {
      ...init,
      headers,
      cache: "no-store"
    });
  } catch (error) {
    const detail = error instanceof Error ? error.message : "backend request failed";
    return new Response(JSON.stringify({ detail: `Backend unavailable: ${detail}` }), {
      status: 502,
      headers: { "Content-Type": "application/json" }
    });
  }
}
