import { NextRequest, NextResponse } from "next/server";

import { backendFetch } from "@/app/api/_lib/server-api";

type Params = {
  params: Promise<{ conversationId: string; runId: string }>;
};

export async function GET(request: NextRequest, { params }: Params): Promise<NextResponse> {
  const { conversationId, runId } = await params;
  const lastEventId = request.nextUrl.searchParams.get("lastEventId");
  const headers: HeadersInit = {};
  if (lastEventId) {
    headers["Last-Event-ID"] = lastEventId;
  }

  const response = await backendFetch(
    `/v1/conversations/${encodeURIComponent(conversationId)}/runs/${encodeURIComponent(runId)}/events`,
    {
      method: "GET",
      headers
    }
  );

  if (!response.body) {
    const text = await response.text();
    return new NextResponse(text, {
      status: response.status,
      headers: {
        "Content-Type": response.headers.get("Content-Type") ?? "application/json"
      }
    });
  }

  return new NextResponse(response.body, {
    status: response.status,
    headers: {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache, no-transform",
      Connection: "keep-alive"
    }
  });
}
