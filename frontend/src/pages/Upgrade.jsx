import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { http } from "@/lib/api";
import { TEST_MODE_NOTE, billingError, createCheckout, errorCode, getBilling } from "@/lib/billing";
import { PLAN_NAMES, withNext } from "@/lib/nextPath";
import ChangePlanDialog from "@/components/ChangePlanDialog";
import { useUsage } from "@/lib/usage";
import { ArrowLeft, Check, Loader2 } from "lucide-react";
import AppIcon from "@/components/AppIcon";

const PLANNED_PRICING = {
  scholar: { price_cents: 899, intro_offer: { price_cents: 699, months: 3 } },
  deans_list: { price_cents: 1399, intro_offer: { price_cents: 1199, months: 3 } },
};

export default function Upgrade() {
  const [plans, setPlans] = useState(null);
  const [checkoutAvailable, setCheckoutAvailable] = useState(false);
  const [signedIn, setSignedIn] = useState(true);
  const [billing, setBilling] = useState(null);
  const [changing, setChanging] = useState(null);
  const [busy, setBusy] = useState(null);
  const [err, setErr] = useState("");
  const [errCode, setErrCode] = useState("");
  const [loadFailed, setLoadFailed] = useState(false);
  const starting = useRef(false);
  const { usage, refresh } = useUsage();
  const nav = useNavigate();
  const [params] = useSearchParams();
  const chosen = params.get("plan");

  useEffect(() => {
    const previousTitle = document.title;
    const existingDescription = document.querySelector('meta[name="description"]');
    const description = existingDescription || document.createElement("meta");
    const previousDescription = existingDescription?.content;
    if (!existingDescription) {
      description.name = "description";
      document.head.appendChild(description);
    }
    document.title = "Syllo Plans & Pricing | Study Planner for Students";
    description.content = "Compare Syllo study plans for subjects, notes, timetables, tasks, focus sessions, and progress. Start free and choose the study help that fits your routine.";
    return () => {
      document.title = previousTitle;
      if (existingDescription) description.content = previousDescription;
      else description.remove();
    };
  }, []);

  const load = useCallback(async () => {
    setLoadFailed(false);
    try {
      const { data } = await http.get("/billing/plans");
      const available = Boolean(data.checkout_available);
      const member = data.signed_in ?? true;
      // Buttons depend on what the student already has, so wait for both.
      setBilling(available && member ? await getBilling() : null);
      setSignedIn(member);
      setCheckoutAvailable(available);
      setPlans(data.plans);
    } catch { setLoadFailed(true); }
  }, []);
  useEffect(() => { void load(); }, [load]);
  useEffect(() => { void refresh(); }, [refresh]);

  const upgrade = async (planId) => {
    if (!signedIn) { nav(withNext("/register", `/upgrade?plan=${planId}`)); return; }
    if (starting.current) return;
    starting.current = true;
    setBusy(planId); setErr(""); setErrCode("");
    try {
      const data = await createCheckout(planId);
      window.location.href = data.url;
    } catch (e) {
      setErr(billingError(e, "We couldn't open checkout. Please try again in a moment."));
      setErrCode(errorCode(e));
      setBusy(null); starting.current = false;
    }
  };

  const status = billing?.status;
  const subscribed = ["active", "ending", "payment_problem", "paused", "refunded"].includes(status);
  const currentPlan = !signedIn ? null : subscribed && status !== "refunded" ? billing.subscription.plan.id : billing?.plan.id || usage?.plan?.id || "freshman";
  const kept = billing?.kept_plan?.id;
  const introUsed = Boolean(billing?.intro_used);
  const planBlocked = subscribed && (status !== "active" || billing.confirming || !billing.has_access);

  return (
    <div className="space-y-8" data-testid="upgrade-page">
      <div className="space-y-2">
        <AppIcon alt="Syllo" />
        <button onClick={() => nav(-1)} className="btn btn-ghost px-2! py-1! -ml-2 mb-2 text-xs" data-testid="upgrade-back"><ArrowLeft className="w-3.5 h-3.5" /> Back</button>
        <div className="section-title mb-2">Your plan</div>
        <h1 className="page-title">Study plans that fit your routine</h1>
        <p className="text-muted-foreground mt-2 max-w-lg">
          Every plan includes subjects, notes, a timetable, tasks, focus sessions, and progress.
        </p>
        <p className="text-muted-foreground mt-2 max-w-lg">
          {checkoutAvailable
            ? "Start free. Upgrade when you want more study helps. Cancel anytime and keep your plan until the end of the time you've paid for."
            : "Freshman is available now. Paid plans are coming soon."}
        </p>
      </div>

      {err && <div role="alert" className="text-destructive text-sm">{err} {["already_subscribed", "payment_processing"].includes(errCode) && <Link className="underline" to="/billing">Go to billing</Link>}</div>}
      {checkoutAvailable && <p className="notice">{TEST_MODE_NOTE}</p>}
      {signedIn && checkoutAvailable && !subscribed && PLAN_NAMES[chosen] && <p role="status" className="notice">You chose {PLAN_NAMES[chosen]}. Ready when you are.</p>}
      {billing?.unfinished_checkout && <div className="notice"><p className="flex-1">You have an unfinished checkout for {billing.unfinished_checkout.plan}. Continue it, or choose a different plan below.</p>
        <Link className="btn btn-outline" to={`/checkout?_ptxn=${billing.unfinished_checkout.id}`}>Continue checkout</Link></div>}
      {planBlocked && <div className="notice"><p className="flex-1">{status === "payment_problem" ? "Update your card before changing plan."
        : status === "ending" ? "Your plan is set to end. Choose Keep my plan on your billing page before changing it."
          : status === "refunded" ? "Your last payment was refunded. End that plan on your billing page before choosing a new one."
          : status === "paused" ? "Your plan is paused, so it can't be changed right now." : "We're still confirming your last payment. You can change plan after that."}</p>
        <Link className="btn btn-outline" to="/billing">Go to billing</Link></div>}
      {loadFailed && <div role="alert" className="notice"><p className="flex-1">We couldn't load the plans. Check your connection and try again.</p><button className="btn btn-outline" onClick={load}>Try again</button></div>}
      {!plans && !loadFailed && <p role="status">Loading plans…</p>}

      <div className="grid grid-cols-1 md:grid-cols-3 gap-5">
        {(plans || []).map((p) => {
          const active = currentPlan === p.id;
          const isFree = p.price_cents === 0;
          const pricing = !checkoutAvailable && PLANNED_PRICING[p.id] ? PLANNED_PRICING[p.id] : introUsed ? { ...p, intro_offer: undefined } : p;
          const shownPrice = pricing.intro_offer?.price_cents ?? pricing.price_cents;
          const freshmanAllowance = isFree && active ? (usage?.monthly_allowance ?? p.credits) : p.credits;
          const benefits = isFree
            ? [
                "Subjects, notes, tasks and timetable",
                "Focus sessions and study progress",
                freshmanAllowance >= (usage?.free_milestone_max ?? 40)
                  ? `${freshmanAllowance} study helps monthly, unlocked through free study milestones`
                  : `${freshmanAllowance} study helps monthly; unlock ${usage?.free_milestone_max ?? 40} monthly through free study milestones`,
              ]
            : p.id === "scholar"
              ? ["Everything in Freshman", `${p.credits} study helps monthly`]
              : ["Everything in Scholar", `${p.credits} study helps monthly instead of 250`];
          return (
            <div
              key={p.id}
              className={`card-elevated p-6 relative flex flex-col ${p.id === (PLAN_NAMES[chosen] ? chosen : "scholar") ? "ring-1 ring-ring/40" : ""}`}
              data-testid={`plan-${p.id}`}
            >
              <div className="section-title mb-2">{p.name}</div>
              <div className="flex items-baseline gap-1">
                <span className="font-serif text-4xl">${(shownPrice / 100).toFixed(2)}</span>
                {!isFree && <span className="text-sm text-muted-foreground">/ month</span>}
              </div>
              {pricing.intro_offer && (
                <div className="mt-1 text-sm">
                  <div className="text-foreground">for your first {pricing.intro_offer.months} months</div>
                  <div className="text-muted-foreground">Then ${(pricing.price_cents / 100).toFixed(2)} / month</div>
                </div>
              )}
              <ul className="mt-5 space-y-2 flex-1">
                {benefits.map((benefit) => (
                  <li key={benefit} className="flex items-start gap-2 text-sm text-muted-foreground">
                    <Check aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0 text-primary" />
                    <span>{benefit}</span>
                  </li>
                ))}
              </ul>
              <div className="mt-6">
                {active ? (
                  <button className="btn btn-outline w-full" disabled data-testid={`plan-current-${p.id}`}>{subscribed && billing.has_access && !billing.confirming && billing.plan.id !== p.id ? "Starts at your next payment" : "Your current plan"}</button>
                ) : isFree ? (
                  !signedIn ? <Link className="btn btn-outline w-full" to="/register">Start free</Link>
                    : subscribed && status !== "ending" ? <Link className="btn btn-outline w-full" to="/billing">{kept ? "Manage your plan" : "Cancel to return to Freshman"}</Link>
                      : <button className="btn btn-outline w-full" disabled>Free forever</button>
                ) : kept === p.id || (kept === "deans_list" && p.id === "scholar") ? (
                  <button className="btn btn-outline w-full" disabled data-testid={`plan-included-${p.id}`}>{kept === p.id ? "Yours at no cost" : "Included in your plan"}</button>
                ) : !checkoutAvailable ? (
                  <button
                    className="btn btn-outline w-full"
                    disabled
                    data-testid={`plan-upgrade-${p.id}`}
                  >
                    Coming soon
                  </button>
                ) : (
                  <button
                    className={`btn w-full ${p.id === "scholar" ? "btn-primary" : "btn-outline"}`}
                    onClick={() => (subscribed ? setChanging(p) : upgrade(p.id))}
                    disabled={Boolean(busy) || planBlocked}
                    data-testid={`plan-upgrade-${p.id}`}
                  >
                    {busy === p.id ? <><Loader2 aria-hidden="true" className="w-4 h-4 animate-spin" /> Opening checkout…</> : !signedIn ? `Choose ${p.name}` : subscribed ? `Change to ${p.name}` : `Upgrade to ${p.name}`}
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {checkoutAvailable && plans && (
        <div className="text-xs text-muted-foreground max-w-2xl mx-auto space-y-2">
          {!signedIn && <p>You'll sign in or create a free account first.</p>}
          <p>Prices are in US dollars. Any tax is added at checkout before you pay. Plans renew monthly until you cancel. Payments are handled by Paddle, so your card statement will show PADDLE.NET.</p>
          <p>Study helps refill on the 1st of each month, not on your payment date. Helps you've already used this month still count when you change plan. If you upgrade partway through a billing period, you pay for the days left and get that share of the extra helps until your next payment. Bonus helps don't carry over to a paid plan. Using someone else's card? Ask them first.</p>
        </div>
      )}
      {changing && <ChangePlanDialog plan={changing} currentName={billing.plan.name} refillAt={billing.helps_refill_at} onClose={() => { setChanging(null); void load(); }}
        onChanged={summary => {
          void refresh();
          // While it is being confirmed, the billing page says so itself.
          nav("/billing", { state: { message: summary.confirming ? "" : summary.subscription?.changes_to ? "Your plan change is booked." : "Your plan is up to date." } });
        }} />}
      {!checkoutAvailable && plans && <div className="text-xs text-muted-foreground text-center">Planned pricing preview. Subscriptions are not available yet.</div>}
    </div>
  );
}
