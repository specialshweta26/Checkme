export const dynamic = "force-dynamic";

/** Liveness, and the commit this image was built from: shows when a deploy is live. */
export function GET() {
  return Response.json({ ok: true, commit: (process.env.GIT_COMMIT || "").slice(0, 12) });
}
