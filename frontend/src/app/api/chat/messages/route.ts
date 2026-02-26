import { NextRequest, NextResponse } from "next/server";

import { backendFetch } from "@/app/api/_lib/server-api";

type MessageRequestBody = {
  conversationId: string;
  content: string;
};

export async function POST(request: NextRequest): Promise<NextResponse> {
  const body = (await request.json()) as MessageRequestBody;
  const idempotencyKey = request.headers.get("Idempotency-Key") ?? crypto.randomUUID();

  const response = await backendFetch(
    `/v1/conversations/${encodeURIComponent(body.conversationId)}/messages?stream=false`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "Idempotency-Key": idempotencyKey
      },
      body: JSON.stringify({ content: body.content })
    }
  );

  const text = await response.text();
  return new NextResponse(text, {
    status: response.status,
    headers: {
      "Content-Type": response.headers.get("Content-Type") ?? "application/json"
    }
  });
}
