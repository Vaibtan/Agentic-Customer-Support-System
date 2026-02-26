import { NextRequest, NextResponse } from "next/server";

import { backendFetch } from "@/app/api/_lib/server-api";

export async function GET(request: NextRequest): Promise<NextResponse> {
  const query = request.nextUrl.searchParams.toString();
  const path = query ? `/v1/escalations?${query}` : "/v1/escalations";
  const response = await backendFetch(path, { method: "GET" });
  const text = await response.text();
  return new NextResponse(text, {
    status: response.status,
    headers: {
      "Content-Type": response.headers.get("Content-Type") ?? "application/json"
    }
  });
}

