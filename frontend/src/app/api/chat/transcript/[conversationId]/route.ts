import { NextResponse } from "next/server";

import { backendFetch } from "@/app/api/_lib/server-api";

type Params = {
  params: Promise<{ conversationId: string }>;
};

export async function GET(_request: Request, { params }: Params): Promise<NextResponse> {
  const { conversationId } = await params;
  const response = await backendFetch(`/v1/conversations/${encodeURIComponent(conversationId)}/transcript`);
  const text = await response.text();
  return new NextResponse(text, {
    status: response.status,
    headers: {
      "Content-Type": response.headers.get("Content-Type") ?? "application/json"
    }
  });
}
