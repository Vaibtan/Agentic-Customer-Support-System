import { NextRequest, NextResponse } from "next/server";

import { backendFetch } from "@/app/api/_lib/server-api";

type Params = {
  params: Promise<{ escalationId: string }>;
};

export async function PATCH(request: NextRequest, { params }: Params): Promise<NextResponse> {
  const { escalationId } = await params;
  const body = await request.text();
  const response = await backendFetch(`/v1/escalations/${encodeURIComponent(escalationId)}`, {
    method: "PATCH",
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

