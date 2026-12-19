import { NextRequest, NextResponse } from "next/server";

const base = (process.env.API_INTERNAL_URL || "http://127.0.0.1:8000").replace(
  /\/$/,
  "",
);
const mutation =
  /^(?:appointments\/(?:walkin|[a-f0-9-]{36}\/cancel)|conversations\/[a-f0-9-]{36}\/(?:reply|state)|simulator\/send)$/i;

async function proxy(
  req: NextRequest,
  context: { params: Promise<{ path: string[] }> },
) {
  const path = (await context.params).path.join("/");
  const reading = req.method === "GET";
  if (reading ? path !== "overview" : !mutation.test(path)) {
    return NextResponse.json(
      { detail: "Unknown Desk endpoint" },
      { status: 404 },
    );
  }
  if (!reading && req.headers.get("sec-fetch-site") === "cross-site") {
    return NextResponse.json(
      { detail: "Cross-site request denied" },
      { status: 403 },
    );
  }

  const headers = new Headers();
  const key = process.env.DESK_API_KEY;
  if (key) headers.set("X-Desk-Key", key);
  if (!reading) headers.set("Content-Type", "application/json");
  const url = new URL(`${base}/desk/${path}`);
  const date = req.nextUrl.searchParams.get("target_date");
  if (reading && date) url.searchParams.set("target_date", date);

  try {
    const response = await fetch(url, {
      method: req.method,
      headers,
      cache: "no-store",
      redirect: "error",
      body: reading ? undefined : await req.text(),
      signal: AbortSignal.timeout(10000),
    });
    return new NextResponse(await response.text(), {
      status: response.status,
      headers: {
        "Content-Type": "application/json",
        "Cache-Control": "private, no-store",
      },
    });
  } catch {
    return NextResponse.json(
      { detail: "Cannot reach the Desk API." },
      { status: 502 },
    );
  }
}

export const GET = proxy;
export const POST = proxy;
