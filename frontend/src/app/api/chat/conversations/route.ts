import { NextRequest, NextResponse } from "next/server";

import { backendFetch } from "@/app/api/_lib/server-api";

export async function GET(request: NextRequest): Promise<NextResponse> {
  const searchParams = request.nextUrl.searchParams;
  const queryString = searchParams.toString();
  const path = queryString ? `/v1/conversations?${queryString}` : "/v1/conversations";
  const response = await backendFetch(path, { method: "GET" });

  const text = await response.text();
  return new NextResponse(text, {
    status: response.status,
    headers: {
      "Content-Type": response.headers.get("Content-Type") ?? "application/json"
    }
  });
}

export async function POST(request: NextRequest): Promise<NextResponse> {
  const body = await request.text();
  const response = await backendFetch("/v1/conversations", {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body
  });

  const text = await response.text();
  return new NextResponse(text, {
    status: response.status,
    headers: {
      "Content-Type": response.headers.get("Content-Type") ?? "application/json"
    }
  });
}
