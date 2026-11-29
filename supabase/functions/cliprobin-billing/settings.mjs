const credentialFields = ["ACCESS_TOKEN", "WEBHOOK_SECRET", "ORGANIZATION_ID", "PRODUCT_ID"];

/**
 * Select one complete credential source before validating it in the billing handler.
 * An empty namespaced field still selects that profile, so incomplete staged
 * settings can never borrow credentials from the legacy connection.
 * @param {(name: string) => string | undefined} readEnv
 */
export function resolvePolarSettings(readEnv) {
  const environment = readEnv("POLAR_ENVIRONMENT") ?? "sandbox";
  const testMode = environment === "sandbox";
  const prefix = testMode ? "POLAR_SANDBOX_" : environment === "production" ? "POLAR_LIVE_" : null;
  /** @type {Array<string | undefined>} */
  let values = [];
  if (prefix) {
    const selected = credentialFields.map((field) => readEnv(prefix + field));
    values = selected.some((value) => value !== undefined)
      ? selected
      : credentialFields.map((field) => readEnv("POLAR_" + field));
  }
  return {
    environment,
    testMode,
    polarToken: values[0] ?? "",
    webhookSecret: values[1] ?? "",
    organizationId: values[2] ?? "",
    productId: values[3] ?? "",
  };
}
