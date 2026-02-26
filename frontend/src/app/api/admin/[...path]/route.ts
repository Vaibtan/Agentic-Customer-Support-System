import { NextRequest, NextResponse } from "next/server";

import { backendFetch } from "@/app/api/_lib/server-api";

type Params = {
  params: Promise<{ path: string[] }>;
};

async function proxyToBackend(
  request: NextRequest,
  params: Params,
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE"
): Promise<NextResponse> {
  const { path } = await params.params;
  const joinedPath = path.join("/");
  const query = request.nextUrl.searchParams.toString();
  const backendPath = query ? `/v1/admin/${joinedPath}?${query}` : `/v1/admin/${joinedPath}`;

  const init: RequestInit = {
    method,
    headers: {}
  };
  if (method !== "GET" && method !== "DELETE") {
    init.headers = { "Content-Type": "application/json" };
    init.body = await request.text();
  }

  const response = await backendFetch(backendPath, init);
  const text = await response.text();
  return new NextResponse(text, {
    status: response.status,
    headers: {
      "Content-Type": response.headers.get("Content-Type") ?? "application/json"
    }
  });
}

export async function GET(request: NextRequest, params: Params): Promise<NextResponse> {
  return proxyToBackend(request, params, "GET");
}

export async function POST(request: NextRequest, params: Params): Promise<NextResponse> {
  return proxyToBackend(request, params, "POST");
}

export async function PUT(request: NextRequest, params: Params): Promise<NextResponse> {
  return proxyToBackend(request, params, "PUT");
}

export async function PATCH(request: NextRequest, params: Params): Promise<NextResponse> {
  return proxyToBackend(request, params, "PATCH");
}

export async function DELETE(request: NextRequest, params: Params): Promise<NextResponse> {
  return proxyToBackend(request, params, "DELETE");
}

