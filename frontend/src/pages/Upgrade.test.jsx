import React from "react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

const plans = [
  { id: "freshman", name: "Freshman", price_cents: 0, credits: 10, features: [] },
  { id: "scholar", name: "Scholar", price_cents: 899, credits: 250, features: [] },
  {
    id: "deans_list",
    name: "Dean's List",
    price_cents: 1399,
    credits: 800,
    features: [],
    intro_offer: { price_cents: 1199, months: 3 },
  },
];

vi.mock("@/lib/api", () => ({
  http: { get: vi.fn(() => Promise.resolve({ data: { plans, checkout_available: false } })) },
  formatError: (error) => String(error),
}));
vi.mock("@/lib/billing", async importOriginal => ({ ...(await importOriginal()), createCheckout: vi.fn(), getBilling: vi.fn(), previewPlanChange: vi.fn(), changePlan: vi.fn() }));
vi.mock("@/lib/usage", () => ({
  useUsage: () => ({ usage: {
    plan: { id: "freshman" },
    free_start: 10,
    free_milestone_max: 40,
    free_max: 100,
  }, refresh: vi.fn() }),
}));

import Upgrade from "./Upgrade";
import { http } from "@/lib/api";
import { changePlan, createCheckout, getBilling, previewPlanChange } from "@/lib/billing";

describe("upgrade pricing", () => {
  beforeEach(() => vi.clearAllMocks());

  it("shows planned intro and regular prices while checkout is unavailable", async () => {
    render(<MemoryRouter><Upgrade /></MemoryRouter>);

    expect(screen.getByRole("heading", { name: "Study plans that fit your routine" })).toBeInTheDocument();
    expect(screen.getByText(/Every plan includes subjects, notes, a timetable, tasks, focus sessions, and progress/i)).toBeInTheDocument();
    expect(await screen.findByText("$6.99")).toBeInTheDocument();
    expect(screen.getByText("$11.99")).toBeInTheDocument();
    expect(screen.queryByText("$10.99")).not.toBeInTheDocument();
    expect(screen.getAllByText("for your first 3 months")).toHaveLength(2);
    expect(screen.getByText("Then $8.99 / month")).toBeInTheDocument();
    expect(screen.getByText("Then $13.99 / month")).toBeInTheDocument();
    expect(screen.getByText(/planned pricing/i)).toBeInTheDocument();
    expect(screen.queryByText(/invite|balance is capped|Most popular|upload/i)).not.toBeInTheDocument();
  });

  it("lists the included tools and correct help allowance on each plan", async () => {
    render(<MemoryRouter><Upgrade /></MemoryRouter>);

    const freshman = await screen.findByTestId("plan-freshman");
    expect(within(freshman).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Subjects, notes, tasks and timetable",
      "Focus sessions and study progress",
      "10 study helps monthly; unlock 40 monthly through free study milestones",
    ]);
    expect(within(screen.getByTestId("plan-scholar")).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Everything in Freshman",
      "250 study helps monthly",
    ]);
    expect(within(screen.getByTestId("plan-deans_list")).getAllByRole("listitem").map((item) => item.textContent)).toEqual([
      "Everything in Scholar",
      "800 study helps monthly instead of 250",
    ]);
  });

  it("sets a descriptive pricing-page title and summary", () => {
    render(<MemoryRouter><Upgrade /></MemoryRouter>);

    expect(document.title).toBe("Syllo Plans & Pricing | Study Planner for Students");
    expect(document.querySelector('meta[name="description"]')?.content).toContain("subjects, notes, timetables, tasks, focus sessions");
  });

  it("shows paid plans as coming soon without offering checkout", async () => {
    render(<MemoryRouter><Upgrade /></MemoryRouter>);

    expect(await screen.findByTestId("plan-upgrade-scholar")).toBeDisabled();
    expect(screen.getByTestId("plan-upgrade-scholar")).toHaveTextContent("Coming soon");
    expect(screen.getByTestId("plan-upgrade-deans_list")).toBeDisabled();
    expect(screen.getByText(/Freshman is available now/i)).toBeInTheDocument();
    expect(screen.queryByText(/Payments processed by Stripe/i)).not.toBeInTheDocument();
  });
});

describe("buying and changing plans", () => {
  const free = { status: "free", plan: { id: "freshman", name: "Freshman" }, subscription: null, intro_used: false, helps_refill_at: "2027-01-01T00:00:00Z" };
  const scholar = { ...free, status: "active", has_access: true, intro_used: true, plan: { id: "scholar", name: "Scholar" }, subscription: { plan: { id: "scholar", name: "Scholar" } } };
  const open = (billing, path = "/upgrade", signedIn = true) => {
    vi.clearAllMocks();
    http.get.mockResolvedValue({ data: { plans, checkout_available: true, sandbox: true, signed_in: signedIn } });
    getBilling.mockResolvedValue(billing);
    function Location() { const location = useLocation(); return <output data-testid="location">{location.pathname}{location.search}</output>; }
    render(<MemoryRouter initialEntries={[path]}><Upgrade /><Location /></MemoryRouter>);
  };

  it("starts one checkout however often the buttons are pressed", async () => {
    open(free);
    createCheckout.mockReturnValue(new Promise(() => {}));
    const button = await screen.findByRole("button", { name: "Upgrade to Scholar" });
    fireEvent.click(button); fireEvent.click(button);
    fireEvent.click(screen.getByTestId("plan-upgrade-deans_list"));
    expect(createCheckout).toHaveBeenCalledOnce();
    expect(button).toHaveTextContent("Opening checkout…");
    expect(screen.getByTestId("plan-upgrade-deans_list")).toBeDisabled();
  });

  it("explains a failed start in plain words and allows another try", async () => {
    open(free);
    createCheckout.mockRejectedValue({ response: { status: 409, data: { detail: { code: "already_subscribed", message: "You already have a plan." } } } });
    fireEvent.click(await screen.findByRole("button", { name: "Upgrade to Scholar" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("You already have a plan. Go to billing");
    expect(screen.getByRole("button", { name: "Upgrade to Scholar" })).toBeEnabled();
  });

  it("sends signed-out visitors to register and remembers the plan", async () => {
    open(free, "/pricing", false);
    expect(await screen.findByRole("link", { name: "Start free" })).toBeInTheDocument();
    expect(screen.queryByText("Your current plan")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Choose Scholar" }));
    expect(screen.getByTestId("location")).toHaveTextContent("/register?next=%2Fupgrade%3Fplan%3Dscholar");
    expect(createCheckout).not.toHaveBeenCalled();
  });

  it("lets a subscriber change plan only after seeing the cost, never through a second checkout", async () => {
    open(scholar);
    previewPlanChange.mockResolvedValue({ plan: "Dean's List", upgrade: true, due_now: 312, next_amount: 1399, currency: "USD", next_payment_at: "2027-01-20T00:00:00Z", helps_used: 5, helps_after: 520, monthly_helps: 800 });
    changePlan.mockResolvedValue({ ...scholar, confirming: true });
    fireEvent.click(await screen.findByRole("button", { name: "Change to Dean's List" }));
    const pay = await screen.findByRole("button", { name: /Pay .*3\.12 and change/ });
    fireEvent.click(pay); fireEvent.click(pay);
    await waitFor(() => expect(screen.getByTestId("location")).toHaveTextContent("/billing"));
    expect(changePlan).toHaveBeenCalledOnce();
    expect(changePlan).toHaveBeenCalledWith("deans_list", expect.objectContaining({ upgrade: true, next_payment_at: "2027-01-20T00:00:00Z" }));
    expect(createCheckout).not.toHaveBeenCalled();
  });

  it("explains undoing a planned downgrade", async () => {
    open({ ...scholar, plan: { id: "deans_list", name: "Dean's List" }, subscription: { ...scholar.subscription, changes_to: "Scholar" } });
    previewPlanChange.mockResolvedValue({ plan: "Dean's List", upgrade: false, due_now: 0, next_amount: 1399, currency: "USD", next_payment_at: "2027-01-20T12:00:00Z", helps_used: 5, helps_after: null, monthly_helps: 800 });
    expect(await screen.findByRole("button", { name: "Starts at your next payment" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Change to Dean's List" }));
    expect(await screen.findByText(/You'll stay on Dean's List, and your planned change will be cancelled/)).toBeInTheDocument();
  });

  it("offers no confirm button when the cost is unknown", async () => {
    open(scholar);
    previewPlanChange.mockRejectedValue(new Error("Network Error"));
    fireEvent.click(await screen.findByRole("button", { name: "Change to Dean's List" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("We couldn't work out the cost, so nothing has changed.");
    expect(screen.queryByRole("button", { name: /change$/i })).not.toBeInTheDocument();
  });

  it("blocks plan changes during a payment problem and hides a used intro price", async () => {
    open({ ...scholar, status: "payment_problem" });
    expect(await screen.findByText("Update your card before changing plan.")).toBeInTheDocument();
    expect(screen.getByTestId("plan-upgrade-deans_list")).toBeDisabled();
    expect(screen.queryByText(/for your first/)).not.toBeInTheDocument();
  });

  it("can be retried when plans do not load", async () => {
    open(free);
    http.get.mockRejectedValueOnce(new Error("Network Error"));
    document.body.innerHTML = "";
    render(<MemoryRouter><Upgrade /></MemoryRouter>);
    http.get.mockResolvedValue({ data: { plans, checkout_available: false } });
    const retry = screen.queryByRole("button", { name: "Try again" }) || await screen.findByRole("button", { name: "Try again" });
    fireEvent.click(retry);
    expect(await screen.findByTestId("plan-scholar")).toBeInTheDocument();
  });
});
