import { describe, expect, it } from "vitest";
import config from "../../next.config";

async function headers(): Promise<Record<string, string>> {
  const [rule] = await config.headers!();
  expect(rule.source).toBe("/(.*)");
  return Object.fromEntries(rule.headers.map((h) => [h.key, h.value]));
}

describe("security headers", () => {
  it("forbids framing, sniffing and unused browser features", async () => {
    const all = await headers();
    expect(all["X-Frame-Options"]).toBe("DENY");
    expect(all["X-Content-Type-Options"]).toBe("nosniff");
    expect(all["Referrer-Policy"]).toBe("strict-origin-when-cross-origin");
    expect(all["Permissions-Policy"]).toBe("microphone=(self), camera=(), geolocation=()");
    expect(config.poweredByHeader).toBe(false);
  });

  it("limits scripts to the site and connections to the API and Gemini Live", async () => {
    const policy = (await headers())["Content-Security-Policy"];
    expect(policy).toContain("default-src 'self'");
    expect(policy).toContain("connect-src 'self' http://localhost:8000 wss://generativelanguage.googleapis.com");
    expect(policy).toContain("frame-ancestors 'none'");
    expect(policy).toContain("form-action 'self'");
    expect(policy).not.toContain("unsafe-eval"); // development only
  });
});
