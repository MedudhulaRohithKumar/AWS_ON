/**
 * Xenon Frontend Configuration
 * Leave API_BASE_URL empty when served via unified FastAPI or set to API Gateway HTTP API URL.
 */
window.XENON_CONFIG = {
  API_BASE_URL: "",
  APP_NAME: "xenon",
  APP_FULL_NAME: "Xenon — Infra, CI/CD, Owner Control & AI Log Doctor",
  DEFAULT_REGION: "ap-south-1",
  INACTIVITY_MINUTES: 20,
};

window.OPSPULSE_CONFIG = window.XENON_CONFIG;
window.CSR_CONFIG = window.XENON_CONFIG;
