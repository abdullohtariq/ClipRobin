import assert from "node:assert/strict";
import { test } from "node:test";
import { resolvePolarSettings } from "../../../supabase/functions/cliprobin-billing/settings.mjs";

const accountId = "e5056252-4ab4-4e75-9474-903e405cf551";
const organizationId = "822cb1a7-aa97-43d9-b4ed-bfa8582c25db";
const productId = "b4852c1a-9840-4ba5-9b76-062297d19c03";
const liveOrganizationId = "5c269260-1559-433c-aa51-69c92302cc4b";
const liveProductId = "2e14510b-555b-4d80-88bc-a4becdf3a654";
const subscriptionId = "da0cfd22-bf92-467e-b6cd-82eefac0a894";
const customerId = "fc684218-c58f-414f-b04d-42d773725ac3";
const fields = ["ACCESS_TOKEN", "WEBHOOK_SECRET", "ORGANIZATION_ID", "PRODUCT_ID"];
const legacy = {
  POLAR_ACCESS_TOKEN: "legacy-fixture-token",
  POLAR_WEBHOOK_SECRET: "whsec_legacy-fixture",
  POLAR_ORGANIZATION_ID: organizationId,
  POLAR_PRODUCT_ID: productId,
};
const profile = (prefix) => ({
  [`${prefix}ACCESS_TOKEN`]: `${prefix}fixture-token`,
  [`${prefix}WEBHOOK_SECRET`]: `whsec_${prefix}fixture`,
  [`${prefix}ORGANIZATION_ID`]: prefix === "POLAR_LIVE_" ? liveOrganizationId : organizationId,
  [`${prefix}PRODUCT_ID`]: prefix === "POLAR_LIVE_" ? liveProductId : productId,
});
const resolve = (env) => resolvePolarSettings((name) => env[name]);

test("staging live credentials preserves the default legacy Sandbox connection", () => {
  assert.deepEqual(resolve({ ...legacy, ...profile("POLAR_LIVE_") }), {
    environment: "sandbox", testMode: true, polarToken: legacy.POLAR_ACCESS_TOKEN,
    webhookSecret: legacy.POLAR_WEBHOOK_SECRET, organizationId, productId,
  });
  assert.equal(resolve({ ...legacy, ...profile("POLAR_SANDBOX_"), POLAR_ENVIRONMENT: "production" }).polarToken, legacy.POLAR_ACCESS_TOKEN);
});

test("each environment selects its own complete namespace without reading inactive credentials", () => {
  for (const [environment, prefix, inactive] of [
    ["sandbox", "POLAR_SANDBOX_", "POLAR_LIVE_"],
    ["production", "POLAR_LIVE_", "POLAR_SANDBOX_"],
  ]) {
    const env = { ...legacy, ...profile(prefix), ...profile(inactive), POLAR_ENVIRONMENT: environment };
    const reads = [];
    const settings = resolvePolarSettings((name) => { reads.push(name); return env[name]; });
    assert.equal(settings.polarToken, env[`${prefix}ACCESS_TOKEN`]);
    assert.equal(settings.webhookSecret, env[`${prefix}WEBHOOK_SECRET`]);
    assert.equal(settings.organizationId, env[`${prefix}ORGANIZATION_ID`]);
    assert.equal(settings.productId, env[`${prefix}PRODUCT_ID`]);
    assert.equal(settings.testMode, environment === "sandbox");
    assert.ok(!reads.some((name) => name.startsWith(inactive)));
    assert.ok(!reads.includes("POLAR_ACCESS_TOKEN"));
  }
});

test("any selected namespaced field, including an empty value, prevents legacy mixing", () => {
  for (const [environment, prefix] of [["sandbox", "POLAR_SANDBOX_"], ["production", "POLAR_LIVE_"]]) {
    for (const selectedField of fields) {
      for (const value of ["", "selected-fixture-value"]) {
        const settings = resolve({ ...legacy, POLAR_ENVIRONMENT: environment, [`${prefix}${selectedField}`]: value });
        assert.deepEqual([
          settings.polarToken, settings.webhookSecret, settings.organizationId, settings.productId,
        ], fields.map((field) => field === selectedField ? value : ""), `${environment}: ${selectedField}`);
      }
    }
  }
});

async function loadHandler(env) {
  let handler;
  globalThis.Deno = {
    env: { get: (name) => env[name] },
    serve: (callback) => { handler = callback; },
  };
  try {
    const url = new URL("../../../supabase/functions/cliprobin-billing/index.ts", import.meta.url);
    url.searchParams.set("settings-fixture", crypto.randomUUID());
    await import(url.href);
  } finally {
    delete globalThis.Deno;
  }
  return handler;
}

const serviceEnv = {
  ...legacy,
  SUPABASE_URL: "https://db.example.test",
  SUPABASE_ANON_KEY: "fixture-public-key",
  SUPABASE_SERVICE_ROLE_KEY: "fixture-service-key",
  CLIPROBIN_CHECKOUT_SECRET: "disposable-claim-secret-for-profile-tests",
  CLIPROBIN_BILLING_TEST_USER_ID: accountId,
};
const request = (action) => new Request("https://db.example.test/functions/v1/cliprobin-billing", {
  method: "POST", headers: { Authorization: "Bearer fixture-account" }, body: JSON.stringify({ action }),
});

test("partial or invalid profiles disable checkout and webhooks before any provider or billing database access", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async (input) => {
    assert.equal(new URL(input).pathname, "/auth/v1/user");
    return Response.json({ id: accountId });
  });
  const scenarios = [
    { POLAR_ENVIRONMENT: "sandbox", POLAR_SANDBOX_ACCESS_TOKEN: "selected-fixture-token" },
    { POLAR_ENVIRONMENT: "production", POLAR_LIVE_WEBHOOK_SECRET: "" },
    ...["", "live", "Production", "production ", "SANDBOX", "staging"].map((POLAR_ENVIRONMENT) => ({ POLAR_ENVIRONMENT })),
  ];
  for (const scenario of scenarios) {
    const handler = await loadHandler({ ...serviceEnv, ...scenario });
    const plan = await handler(request("plan"));
    assert.equal(plan.status, 200);
    assert.deepEqual(await plan.json(), {
      tier: "free", status: null, activeUntil: null, checkoutAvailable: false, portalAvailable: false,
      testMode: scenario.POLAR_ENVIRONMENT === "sandbox", checkoutUnavailableReason: "setup", hookCredits: null,
    });
    assert.equal((await handler(request("checkout"))).status, 503);
    const webhook = new Request("https://db.example.test/functions/v1/cliprobin-billing/webhook", { method: "POST", body: "{}" });
    assert.equal((await handler(webhook)).status, 503);
  }
  assert.equal(fetch.mock.callCount(), scenarios.length * 2);
});

test("selected profiles keep portal API hosts and database mode isolated", async (t) => {
  for (const environment of ["sandbox", "production"]) {
    await t.test(environment, async (t) => {
      const prefix = environment === "sandbox" ? "POLAR_SANDBOX_" : "POLAR_LIVE_";
      const env = { ...serviceEnv, ...profile("POLAR_SANDBOX_"), ...profile("POLAR_LIVE_"), POLAR_ENVIRONMENT: environment };
      const host = environment === "sandbox" ? "sandbox-api.polar.sh" : "api.polar.sh";
      const portalUrl = `${environment === "sandbox" ? "https://sandbox.polar.sh" : "https://polar.sh"}/clip-robin/portal?customer_session_token=fixture`;
      t.mock.method(globalThis, "fetch", async (input, init) => {
        const url = new URL(input);
        if (url.pathname === "/auth/v1/user") return Response.json({ id: accountId });
        if (url.pathname === "/rest/v1/billing_subscriptions") {
          assert.equal(url.searchParams.get("test_mode"), `eq.${environment === "sandbox"}`);
          assert.equal(url.searchParams.get("user_id"), `eq.${accountId}`);
          return Response.json([{ provider_id: subscriptionId, status: "active" }]);
        }
        assert.equal(url.hostname, host);
        assert.equal(init.headers.Authorization, `Bearer ${env[`${prefix}ACCESS_TOKEN`]}`);
        assert.equal(init.headers["Polar-Version"], "2026-10");
        if (url.pathname === `/v1/subscriptions/${subscriptionId}`) {
          return Response.json({ id: subscriptionId, customer_id: customerId,
            customer: { organization_id: env[`${prefix}ORGANIZATION_ID`], external_id: accountId } });
        }
        assert.equal(url.pathname, "/v1/customer-sessions/");
        assert.deepEqual(JSON.parse(init.body), { customer_id: customerId });
        return Response.json({ customer_portal_url: portalUrl });
      });
      const handler = await loadHandler(env);
      const result = await handler(request("portal"));
      assert.equal(result.status, 200);
      assert.deepEqual(await result.json(), { url: portalUrl });
    });
  }
});
