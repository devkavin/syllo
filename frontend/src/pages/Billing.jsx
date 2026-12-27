import React, { useEffect, useRef, useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import Modal from "@/components/Modal";
import { useUsage } from "@/lib/usage";
import { queryKeys } from "@/lib/queryKeys";
import { SUPPORT_EMAIL, TEST_MODE_NOTE, billingError, cancelPlan, formatDate, formatMoney, getBilling, getInvoice, keepPlan, refreshBilling, updateCard } from "@/lib/billing";

const PAYMENT_LABEL = { paid: "Paid", failed: "Didn't go through", refunded: "Refunded", partly_refunded: "Partly refunded", processing: "Processing" };
const CONFIRM_EVERY = 5000;
const CONFIRM_TRIES = 36;

function badge(data) {
  if (data.confirming) return "Confirming payment";
  if (data.status === "ending") return `Ending ${formatDate(data.subscription.ends_at)}`;
  return { free: data.kept_plan ? "No cost" : "Free", active: "Active", payment_problem: "Payment problem", paused: "Paused", ended: "Ended", refunded: "Refunded" }[data.status];
}

export default function Billing() {
  const client = useQueryClient();
  const { state } = useLocation();
  const { refresh: refreshUsage } = useUsage();
  const query = useQuery({ queryKey: queryKeys.billing, queryFn: getBilling, staleTime: 0 });
  const [busy, setBusy] = useState("");
  const [message, setMessage] = useState(state?.message || "");
  const [error, setError] = useState("");
  const [cancelling, setCancelling] = useState(false);
  const running = useRef(false);
  const refreshing = useRef(false);
  const tries = useRef(0);
  const data = query.data;

  const latestUsage = useRef(refreshUsage);
  latestUsage.current = refreshUsage;
  const save = next => { client.setQueryData(queryKeys.billing, next); void latestUsage.current?.(); };
  const latestSave = useRef(save);
  latestSave.current = save;

  // Paddle may know something we have not been told yet, such as a new card.
  useEffect(() => {
    if (!data?.sandbox) return undefined;
    let active = true;
    const sync = async () => {
      if (refreshing.current || running.current) return;
      refreshing.current = true;
      try { const next = await refreshBilling(); if (active && !running.current) latestSave.current(next); }
      catch { /* What is on screen stays correct as of the last update. */ }
      finally { refreshing.current = false; }
    };
    const focus = () => { if (document.visibilityState === "visible") void sync(); };
    void sync();
    document.addEventListener("visibilitychange", focus);
    window.addEventListener("focus", focus);
    const timer = data.confirming ? setInterval(() => { if (++tries.current <= CONFIRM_TRIES) void sync(); }, CONFIRM_EVERY) : null;
    return () => { active = false; clearInterval(timer); document.removeEventListener("visibilitychange", focus); window.removeEventListener("focus", focus); };
  }, [data?.sandbox, data?.confirming]);

  const run = async (name, action, fallback) => {
    if (running.current) return;
    running.current = true;
    setBusy(name); setError(""); setMessage("");
    try { await action(); }
    catch (e) { setError(billingError(e, fallback)); }
    finally { running.current = false; setBusy(""); }
  };
  const openCard = () => run("card", async () => { window.location.assign((await updateCard()).url); }, "We couldn't open Paddle. Please try again in a moment.");
  const keep = () => run("keep", async () => {
    const next = await keepPlan(); save(next);
    setMessage(`Good to have you back. Your plan continues${next.subscription?.next_payment_at ? `, and your next payment is on ${formatDate(next.subscription.next_payment_at)}` : ""}.`);
  }, "We couldn't restore your plan. Please try again before it ends.");
  const cancel = () => run("cancel", async () => {
    const next = await cancelPlan(); save(next); setCancelling(false);
    setMessage(next.status === "ending" ? `Your plan is cancelled. You have ${next.plan.name} until ${formatDate(next.subscription.ends_at)}.` : "Your plan is cancelled.");
  }, `We couldn't confirm the cancellation. Check this page, then try again or email ${SUPPORT_EMAIL}.`);
  const openInvoice = payment => {
    // Opened right away, because browsers block windows that open after a wait.
    const tab = window.open("", "_blank");
    if (tab) tab.opener = null;
    void run(`invoice-${payment.id}`, async () => {
      try { const { url } = await getInvoice(payment.id); if (tab) tab.location.replace(url); else window.location.assign(url); }
      catch (e) { tab?.close(); throw e; }
    }, "We couldn't open that invoice. Please try again in a moment.");
  };

  if (query.isPending) return <div className="max-w-3xl mx-auto"><Header /><p role="status" className="mt-6">Loading your billing details…</p></div>;
  if (!data) return <div className="max-w-3xl mx-auto space-y-4"><Header />
    <p role="alert">We couldn't load your billing details. Your plan hasn't changed because of this. Please try again.</p>
    <button className="btn btn-primary" onClick={() => query.refetch()}>Try again</button></div>;

  const { status, subscription: sub } = data;
  const live = ["active", "ending", "payment_problem"].includes(status);
  const refunded = status === "refunded";
  const latest = data.payments.find(row => row.status === "refunded" || row.status === "partly_refunded");
  const endsNow = status === "payment_problem" || refunded;
  const paidName = sub?.plan.name;
  const fallback = data.kept_plan?.name || "Freshman";
  return <div className="max-w-3xl mx-auto space-y-6" data-testid="billing-page">
    <Header />
    {data.sandbox && <p className="notice">{TEST_MODE_NOTE}</p>}
    {message && <p role="status" className="notice">{message}</p>}
    {error && !cancelling && <p role="alert" className="text-destructive text-sm">{error}</p>}
    {data.confirming && <p role="status" className="notice">We're confirming your payment. Please don't pay again.</p>}
    {data.unfinished_checkout && <div className="notice"><p className="flex-1">You have an unfinished checkout for {data.unfinished_checkout.plan}.</p>
      <Link className="btn btn-outline" to={`/checkout?_ptxn=${data.unfinished_checkout.id}`}>Continue checkout</Link></div>}
    {data.refunded_but_renewing && !refunded && <p role="status" className="notice">Your payment was refunded, but your plan is still set to renew{sub.next_payment_at && ` on ${formatDate(sub.next_payment_at)}`}. Cancel it below if you don't want it.</p>}

    <section className="card p-5 sm:p-6 space-y-5" aria-labelledby="billing-plan">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div><h2 id="billing-plan" className="section-title">Current plan</h2><p className="font-serif text-2xl mt-1">{data.plan.name}</p></div>
        <span className="badge" data-testid="billing-status">{badge(data)}</span>
      </div>
      <p className="text-sm" data-testid="billing-message"><StatusText data={data} /></p>
      <dl className="grid gap-4 sm:grid-cols-2 text-sm">
        <div><dt className="text-muted-foreground">Study helps left</dt><dd className="font-medium">{data.helps_remaining}</dd></div>
        <div><dt className="text-muted-foreground">Helps refill on</dt><dd className="font-medium">{formatDate(data.helps_refill_at)}</dd></div>
      </dl>
      <div className="flex flex-col gap-2 sm:flex-row sm:flex-wrap">
        {(status === "free" || status === "ended") && data.kept_plan?.id !== "deans_list" && <Link className="btn btn-primary" to="/upgrade">See plans</Link>}
        {status === "ending" && <button className="btn btn-primary" onClick={keep} disabled={!!busy}>{busy === "keep" ? "Restoring your plan…" : "Keep my plan"}</button>}
        {status === "active" && data.has_access && <Link className="btn btn-primary" to="/upgrade">Change plan</Link>}
        {live && <button className={`btn ${endsNow ? "btn-primary" : "btn-outline"}`} onClick={openCard} disabled={!!busy}>{busy === "card" ? "Opening Paddle…" : "Update card"}</button>}
        {(status === "active" || endsNow) && <button className="btn btn-outline" onClick={() => { setError(""); setCancelling(true); }} disabled={!!busy}>{refunded ? "End plan now" : "Cancel plan"}</button>}
      </div>
      {live && <p className="text-xs text-muted-foreground">Update card opens Paddle, our payment partner. Changes made there can take a minute to show here.</p>}
      {status === "ended" && <p className="text-xs text-muted-foreground">The first 3 months price is for new subscribers only.</p>}
    </section>

    <section aria-labelledby="billing-payments" className="space-y-3">
      <h2 id="billing-payments" className="text-lg font-semibold">Payments</h2>
      {latest && <p className="text-sm text-muted-foreground">Your payment from {formatDate(latest.date)} was refunded: {formatMoney(latest.refunded, latest.currency)}. Your bank decides how quickly it appears.</p>}
      {data.payments.length === 0 ? <p className="text-sm text-muted-foreground">No payments yet.</p> :
        <ul className="divide-y divide-border border-y border-border">
          {data.payments.map(row => <li key={row.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-3 text-sm">
            <span className="w-40">{formatDate(row.date)}</span>
            <span className="flex-1 min-w-24">{row.plan}</span>
            <span className="font-medium">{formatMoney(row.amount, row.currency)}</span>
            <span className="badge">{PAYMENT_LABEL[row.status] || row.status}</span>
            {row.invoice ? <button className="action-link" onClick={() => openInvoice(row)} disabled={!!busy} aria-label={`View invoice for ${formatDate(row.date)}`}>View invoice</button> : <span className="w-24" />}
          </li>)}
        </ul>}
    </section>

    <p className="text-sm text-muted-foreground">Question about a payment? Email <a className="underline" href={`mailto:${SUPPORT_EMAIL}`}>{SUPPORT_EMAIL}</a>. Paddle handles our payments, so look for PADDLE.NET on your card statement.</p>

    {cancelling && <Modal title={refunded ? `End ${paidName} now?` : `Cancel ${paidName}?`} onClose={() => { if (!busy) setCancelling(false); }}>
      <div className="space-y-4 text-sm">
        <p>{refunded ? `It will stop today and won't renew. You're already on ${fallback}, and you can choose a new plan straight away. ` : endsNow ? `Your plan will end today and you'll move to ${fallback}. ` : `You'll keep ${data.plan.name} until ${formatDate(sub.next_payment_at || data.access_until)}, and you won't be charged for another month. After that you'll move to ${fallback}. `}Your notes, tasks and study history stay.</p>
        <p className="text-muted-foreground">Helps you've already used that month still count, so you may have none left until the 1st. If you come back later, the first 3 months price won't apply.</p>
        {error && <p role="alert" className="text-destructive">{error}</p>}
        <div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
          <button type="button" className="btn btn-primary" onClick={() => setCancelling(false)} disabled={!!busy}>{refunded ? "Not now" : "Keep my plan"}</button>
          <button type="button" className="btn btn-outline" onClick={cancel} disabled={!!busy}>{busy === "cancel" ? "Cancelling…" : refunded ? "End plan now" : "Cancel plan"}</button>
        </div>
      </div>
    </Modal>}
  </div>;
}

function Header() {
  return <div className="space-y-2"><div className="section-title">Your account</div><h1 className="page-title">Billing</h1><p className="text-muted-foreground">Your plan, payments and invoices.</p></div>;
}

function StatusText({ data }) {
  const { status, subscription: sub, has_access: access } = data;
  const fallback = data.kept_plan?.name || "Freshman";
  if (status === "free") return data.kept_plan ? `${fallback} is yours to keep at no cost. There's nothing to pay.` : "You're on Freshman, our free plan.";
  const name = sub.plan.name;
  if (status === "ending") return `Your plan ends on ${formatDate(sub.ends_at)}. You won't be charged for another month. You'll move to ${fallback} after that, and your notes and study work stay.`;
  if (status === "payment_problem") return access
    ? `Your last payment didn't go through. Update your card by ${formatDate(data.access_until)} to keep ${name}.`
    : `Your last payment didn't go through, so you're on ${fallback} for now. Update your card to get ${name} back.`;
  if (status === "refunded") return `Your payment was refunded, so you're on ${fallback} now.${sub.next_payment_at ? ` ${name} is still set to renew on ${formatDate(sub.next_payment_at)}.` : ""} End it now to stop it or to choose a new plan.`;
  if (status === "paused") return `Your plan is paused. Email ${SUPPORT_EMAIL} and we'll help.`;
  if (status === "ended") return `Your ${name} plan ended${sub.ends_at ? ` on ${formatDate(sub.ends_at)}` : ""}. You're on ${fallback} now. Your notes and study work are still here.`;
  const date = formatDate(sub.next_payment_at);
  const amount = formatMoney(sub.next_amount, sub.currency);
  const next = date ? `Your next payment is ${amount ? `${amount} ` : ""}on ${date}.` : "Your plan is active.";
  return sub.changes_to ? `You'll keep ${data.plan.name} until ${date}, then move to ${sub.changes_to}. ${next}` : next;
}
