import { http, formatError } from "./api";

export async function createCheckout(planId) {
  const { data } = await http.post("/billing/checkout", { plan_id: planId });
  return data;
}

export async function createBillingPortal() {
  const { data } = await http.post("/billing/portal", {});
  return data;
}

export const getBilling = async () => (await http.get("/billing/summary")).data;
export const refreshBilling = async () => (await http.post("/billing/refresh", {})).data;
export const previewPlanChange = async planId => (await http.post("/billing/change-plan/preview", { plan_id: planId })).data;
export const changePlan = async (planId, quote) => (await http.post("/billing/change-plan", { plan_id: planId, upgrade: quote.upgrade, next_payment_at: quote.next_payment_at })).data;
export const cancelPlan = async () => (await http.post("/billing/cancel", {})).data;
export const keepPlan = async () => (await http.post("/billing/resume", {})).data;
export const updateCard = async () => (await http.post("/billing/update-card", {})).data;
export const getInvoice = async id => (await http.get(`/billing/payments/${encodeURIComponent(id)}/invoice`)).data;

export const SUPPORT_EMAIL = "hello@heysyntax.com";
export const TEST_MODE_NOTE = "Test mode. No real money is taken. Use a Paddle test card, never a real one.";

/** Our server explains billing errors in plain words. Anything else gets the fallback. */
export function billingError(error, fallback) {
  const detail = error?.response?.data?.detail;
  if (detail?.message) return detail.message;
  if (typeof detail === "string" && error.response.status < 500) return formatError(error);
  return fallback;
}
export const errorCode = error => error?.response?.data?.detail?.code;

/** Paddle amounts are in the currency's smallest unit, which isn't always a hundredth. */
export function formatMoney(amount, currency) {
  if (!Number.isFinite(amount)) return "";
  try {
    const format = new Intl.NumberFormat(undefined, { style: "currency", currency: currency || "USD" });
    return format.format(amount / 10 ** format.resolvedOptions().maximumFractionDigits);
  } catch { return `${(amount / 100).toFixed(2)} ${currency}`; }
}

export function formatDate(iso) {
  const date = new Date(iso || NaN);
  return Number.isNaN(date.getTime()) ? "" : new Intl.DateTimeFormat(undefined, { day: "numeric", month: "long", year: "numeric" }).format(date);
}
