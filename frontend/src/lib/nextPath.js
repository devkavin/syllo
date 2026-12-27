// Where to continue after signing in. Only these pages, so a link can't send anyone elsewhere.
const ALLOWED = /^\/(upgrade|billing|checkout)(\?[A-Za-z0-9_=&-]*)?$/;

export const safeNext = value => (ALLOWED.test(value || "") ? value : null);
export const withNext = (path, next) => (safeNext(next) ? `${path}?next=${encodeURIComponent(next)}` : path);
export const PLAN_NAMES = { scholar: "Scholar", deans_list: "Dean's List" };
export const chosenPlan = next => PLAN_NAMES[new URLSearchParams((safeNext(next) || "").split("?")[1]).get("plan")] || null;
