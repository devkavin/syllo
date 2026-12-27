import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const usage = vi.hoisted(() => ({ value: null, refresh: vi.fn() }));
vi.mock("@/lib/api", () => ({ http: { get: vi.fn(), post: vi.fn() }, formatError: error => String(error) }));
vi.mock("@/lib/usage", () => ({ useUsage: () => ({ usage: usage.value, refresh: usage.refresh }) }));

import { http } from "@/lib/api";
import { formatDate, formatMoney } from "@/lib/billing";
import { chosenPlan, safeNext, withNext } from "@/lib/nextPath";
import PaymentProblemNotice from "@/components/PaymentProblemNotice";
import AdminBilling from "./AdminBilling";
import Billing from "./Billing";
import { PaymentSuccess } from "./Payment";

const NEXT = "2027-01-20T12:00:00Z";
const paid = { id: "txn_1", date: "2026-12-20T12:00:00Z", plan: "Scholar", amount: 699, currency: "USD", refunded: 0, status: "paid", invoice: true };
const active = {
  sandbox: true, plan: { id: "scholar", name: "Scholar" }, status: "active", has_access: true, access_until: NEXT, in_grace: false, confirming: false,
  subscription: { plan: { id: "scholar", name: "Scholar" }, next_payment_at: NEXT, next_amount: 699, currency: "USD", ends_at: null, changes_to: null },
  refunded_but_renewing: false, unfinished_checkout: null, intro_used: true, helps_remaining: 240, helps_refill_at: "2027-01-01T12:00:00Z", payments: [paid],
};
const free = { ...active, status: "free", has_access: false, plan: { id: "freshman", name: "Freshman" }, subscription: null, payments: [] };

function show(data) {
  http.get.mockResolvedValue({ data });
  http.post.mockResolvedValue({ data });
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><Billing /></MemoryRouter></QueryClientProvider>);
}

beforeEach(() => { usage.value = null; });
afterEach(() => { vi.clearAllMocks(); vi.useRealTimers(); sessionStorage.clear(); });

describe("billing page", () => {
  it.each([
    [free, "Free", "You're on Freshman, our free plan.", ["See plans"], ["Cancel plan", "Update card"]],
    [{ ...free, plan: { id: "deans_list", name: "Dean's List" }, kept_plan: { id: "deans_list", name: "Dean's List" } }, "No cost", "Dean's List is yours to keep at no cost", [], ["See plans", "Cancel plan", "Update card"]],
    [{ ...active, status: "payment_problem", has_access: false, plan: { id: "scholar", name: "Scholar" }, kept_plan: { id: "scholar", name: "Scholar" }, subscription: { ...active.subscription, plan: { id: "deans_list", name: "Dean's List" } } }, "Payment problem", "you're on Scholar for now", ["Update card"], []],
    [active, "Active", `Your next payment is $6.99 on ${formatDate(NEXT)}.`, ["Update card", "Cancel plan"], ["Keep my plan"]],
    [{ ...active, status: "ending", subscription: { ...active.subscription, ends_at: NEXT, next_payment_at: null } }, `Ending ${formatDate(NEXT)}`, "You won't be charged for another month", ["Keep my plan"], ["Cancel plan"]],
    [{ ...active, status: "payment_problem" }, "Payment problem", `Update your card by ${formatDate(NEXT)} to keep Scholar`, ["Update card", "Cancel plan"], ["Keep my plan"]],
    [{ ...active, status: "payment_problem", has_access: false }, "Payment problem", "you're on Freshman for now", ["Update card"], []],
    [{ ...active, status: "ended", has_access: false, subscription: { ...active.subscription, ends_at: NEXT } }, "Ended", "Your notes and study work are still here", ["See plans"], ["Cancel plan", "Update card"]],
    [{ ...active, plan: { id: "deans_list", name: "Dean's List" }, subscription: { ...active.subscription, changes_to: "Scholar" } }, "Active", `You'll keep Dean's List until ${formatDate(NEXT)}, then move to Scholar`, [], []],
    [{ ...active, status: "refunded", has_access: false, plan: free.plan, refunded_but_renewing: true }, "Refunded", `Scholar is still set to renew on ${formatDate(NEXT)}`, ["End plan now"], ["Cancel plan", "Change plan", "Keep my plan"]],
  ])("explains status %#", async (data, label, text, shown, hidden) => {
    show(data);
    expect(await screen.findByTestId("billing-status")).toHaveTextContent(label);
    expect(screen.getByTestId("billing-message")).toHaveTextContent(text);
    const action = name => screen.queryByRole("button", { name }) || screen.queryByRole("link", { name });
    shown.forEach(name => expect(action(name)).toBeInTheDocument());
    hidden.forEach(name => expect(action(name)).not.toBeInTheDocument());
    expect(screen.getByText(/No real money is taken/)).toBeInTheDocument();
  });

  it("cancels once, after confirming, and offers to undo it", async () => {
    show(active);
    fireEvent.click(await screen.findByRole("button", { name: "Cancel plan" }));
    expect(screen.getByRole("dialog")).toHaveTextContent(`You'll keep Scholar until ${formatDate(NEXT)}`);
    http.post.mockClear();
    http.post.mockResolvedValue({ data: { ...active, status: "ending", subscription: { ...active.subscription, ends_at: NEXT, next_payment_at: null } } });
    const confirm = screen.getAllByRole("button", { name: "Cancel plan" }).at(-1);
    fireEvent.click(confirm); fireEvent.click(confirm);
    expect(await screen.findByText(/Your plan is cancelled. You have Scholar until/)).toBeInTheDocument();
    expect(http.post.mock.calls.filter(([url]) => url === "/billing/cancel")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Keep my plan" })).toBeInTheDocument();
  });

  it("describes ending a refunded plan correctly", async () => {
    show({ ...active, status: "refunded", has_access: false, plan: free.plan });
    fireEvent.click(await screen.findByRole("button", { name: "End plan now" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveTextContent("End Scholar now?");
    expect(dialog).toHaveTextContent("You're already on Freshman");
    expect(dialog).not.toHaveTextContent("Keep my plan");
  });

  it("keeps the page usable when an action fails", async () => {
    show(active);
    const card = await screen.findByRole("button", { name: "Update card" });
    await waitFor(() => expect(http.post).toHaveBeenCalled());
    http.post.mockRejectedValue(new Error("Network Error"));
    fireEvent.click(card);
    expect(await screen.findByRole("alert")).toHaveTextContent("We couldn't open Paddle. Please try again in a moment.");
    expect(card).toBeEnabled();
  });

  it("offers a retry when billing does not load", async () => {
    http.get.mockRejectedValue(new Error("down"));
    render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}><MemoryRouter><Billing /></MemoryRouter></QueryClientProvider>);
    expect(await screen.findByRole("alert")).toHaveTextContent("We couldn't load your billing details");
    http.get.mockResolvedValue({ data: free });
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));
    expect(await screen.findByTestId("billing-page")).toBeInTheDocument();
  });
});

describe("payment confirmation", () => {
  const open = path => render(<MemoryRouter initialEntries={[path]}><PaymentSuccess /></MemoryRouter>);
  const wait = ms => act(() => vi.advanceTimersByTimeAsync(ms));

  it("says success only when the server confirms", async () => {
    vi.useFakeTimers();
    http.get.mockResolvedValue({ data: { payment_status: "pending" } });
    open("/payment/success?session_id=txn_1");
    await wait(100);
    expect(screen.getByRole("heading")).toHaveTextContent("Confirming your payment");
    http.get.mockImplementation(url => Promise.resolve({ data: url.includes("status") ? { payment_status: "paid" } : active }));
    await wait(2100);
    expect(screen.getByRole("heading")).toHaveTextContent("You're on Scholar");
    expect(usage.refresh).toHaveBeenCalled();
  });

  it("asks the student not to pay again while the webhook is slow, then stops", async () => {
    vi.useFakeTimers();
    http.get.mockResolvedValue({ data: { payment_status: "processing" } });
    open("/payment/success?session_id=txn_1");
    await wait(35_000);
    expect(screen.getByRole("heading")).toHaveTextContent("Still confirming");
    expect(screen.getByText(/Please don't pay again/)).toBeInTheDocument();
    await wait(200_000);
    expect(screen.getByRole("heading")).toHaveTextContent("We haven't confirmed your payment yet");
    const calls = http.get.mock.calls.length;
    await wait(60_000);
    expect(http.get.mock.calls.length).toBe(calls);
    expect(screen.queryByRole("link", { name: "Back to plans" })).not.toBeInTheDocument();
  });

  it.each([[401, "Sign in to see your payment"], [404, "We can't find that payment"]])("explains a %s", async (status, title) => {
    http.get.mockRejectedValue({ response: { status } });
    open("/payment/success?session_id=txn_1");
    expect(await screen.findByRole("heading", { name: title })).toBeInTheDocument();
  });
});

describe("notices, admin and helpers", () => {
  it("shows a dismissible payment problem across the app", () => {
    usage.value = { payment_problem: { plan: "Scholar", has_access: true } };
    render(<MemoryRouter><PaymentProblemNotice /></MemoryRouter>);
    expect(screen.getByText(/Update your card to keep Scholar/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText(/Update your card/)).not.toBeInTheDocument();
  });

  it("shows a later payment problem even after an earlier one was dismissed", () => {
    const problem = { payment_problem: { plan: "Scholar", has_access: true } };
    const page = () => <MemoryRouter><PaymentProblemNotice /></MemoryRouter>;
    usage.value = problem;
    const view = render(page());
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    usage.value = null; view.rerender(page());  // Still loading, so not solved.
    usage.value = problem; view.rerender(page());
    expect(screen.queryByText(/Update your card/)).not.toBeInTheDocument();
    usage.value = { payment_problem: null }; view.rerender(page());
    usage.value = problem; view.rerender(page());
    expect(screen.getByText(/Update your card to keep Scholar/)).toBeInTheDocument();
  });

  it("lists paid, failed and cancelled students for the owner", async () => {
    const row = { user_id: "u1", name: "Asha", email: "asha@example.com", category: "paying", plan: "Scholar", status: "active", has_access: true, subscription_id: "sub_1", last_payment: { amount: 899, currency: "USD", date: NEXT }, failure: null, next_payment_at: NEXT, ends_at: null, notes: [] };
    http.get.mockResolvedValue({ data: { counts: { paying: 1, failed: 1, ending: 0, ended: 0 }, problems: [], rows: [row, { ...row, user_id: "u2", subscription_id: "sub_2", name: "Ben", category: "failed", failure: { code: "declined", date: NEXT } }] } });
    render(<AdminBilling />);
    expect(await screen.findByText("Asha")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Payment failed (1)" }));
    expect(screen.queryByText("Asha")).not.toBeInTheDocument();
    expect(screen.getByText(/\(declined\)/)).toBeInTheDocument();
  });

  it("turns other admins away from the owner page", async () => {
    http.get.mockRejectedValue({ response: { status: 403 } });
    render(<AdminBilling />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Only the owner can open this page.");
  });

  it("continues only to known pages after sign-in", () => {
    expect(safeNext("/upgrade?plan=scholar")).toBe("/upgrade?plan=scholar");
    ["https://evil.test", "//evil.test", "/\\evil.test", "/admin", "/upgrade/../admin", "/billing#x", "javascript:alert(1)", null].forEach(value => expect(safeNext(value)).toBeNull());
    expect(withNext("/login", "/today")).toBe("/login");
    expect(chosenPlan("/upgrade?plan=deans_list")).toBe("Dean's List");
  });

  it("formats money by currency", () => {
    expect(formatMoney(899, "USD")).toBe("$8.99");
    expect(formatMoney(900, "JPY")).toContain("900");
    expect(formatMoney(null, "USD")).toBe("");
  });
});
