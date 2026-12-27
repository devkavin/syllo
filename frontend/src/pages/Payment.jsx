import React, { useEffect, useRef, useState } from "react";
import { useSearchParams, Link } from "react-router-dom";
import { CheckCircle2, Clock, Loader2, XCircle } from "lucide-react";
import { http } from "@/lib/api";
import { useUsage } from "@/lib/usage";
import { SUPPORT_EMAIL, formatDate, getBilling } from "@/lib/billing";
import { withNext } from "@/lib/nextPath";

const FAST_TRIES = 15;  // Every 2 seconds for half a minute,
const ALL_TRIES = 30;   // then every 10 seconds, for about three minutes in all.

export function PaymentSuccess() {
  const [sp] = useSearchParams();
  const sessionId = sp.get("session_id");
  const [status, setStatus] = useState("polling"); // polling | slow | timeout | paid | failed | signed_out | missing
  const [offline, setOffline] = useState(false);
  const [round, setRound] = useState(0);
  const [plan, setPlan] = useState(null);
  const heading = useRef(null);
  const { refresh } = useUsage();
  const latestRefresh = useRef(refresh);
  latestRefresh.current = refresh;

  useEffect(() => {
    if (!sessionId) { setStatus("missing"); return undefined; }
    let stopped = false;
    let timer;
    let tries = 0;
    setStatus("polling"); setOffline(false);
    const poll = async () => {
      tries += 1;
      try {
        const { data } = await http.get(`/billing/status/${encodeURIComponent(sessionId)}`);
        if (stopped) return;
        setOffline(false);
        // Only our server's record of a verified payment counts as success.
        if (data.payment_status === "paid") {
          setStatus("paid");
          void latestRefresh.current?.();
          getBilling().then(summary => { if (!stopped) setPlan(summary); }).catch(() => { /* The success message doesn't depend on it. */ });
          return;
        }
        if (["canceled", "abandoned"].includes(data.payment_status)) { setStatus("failed"); return; }
      } catch (e) {
        if (stopped) return;
        if (e?.response?.status === 401) { setStatus("signed_out"); return; }
        if (e?.response?.status === 404) { setStatus("missing"); return; }
        setOffline(!e?.response);
      }
      if (tries >= ALL_TRIES) { setStatus("timeout"); return; }
      if (tries >= FAST_TRIES) setStatus("slow");
      timer = setTimeout(poll, tries >= FAST_TRIES ? 10_000 : 2000);
    };
    void poll();
    return () => { stopped = true; clearTimeout(timer); };
  }, [sessionId, round]);
  useEffect(() => { heading.current?.focus(); }, [status]);

  const next = plan?.subscription?.next_payment_at;
  const views = {
    polling: { icon: Loader2, spin: true, title: "Confirming your payment", text: "This usually takes a few seconds. You can close this page. Your plan will still update." },
    slow: { icon: Clock, title: "Still confirming", text: "This is taking longer than usual. Please don't pay again. We'll keep checking, and your billing page will show the result." },
    timeout: { icon: Clock, title: "We haven't confirmed your payment yet", text: `Please don't pay again. Check your billing page later. If nothing changes within an hour, email ${SUPPORT_EMAIL} with this reference: ${sessionId}.` },
    paid: { icon: CheckCircle2, title: plan?.has_access ? `You're on ${plan.plan.name}` : "Payment confirmed", text: plan?.has_access ? `You have ${plan.helps_remaining} study helps left this month.${next ? ` Your next payment is on ${formatDate(next)}.` : ""}` : "Your plan is being updated." },
    failed: { icon: XCircle, title: "The payment wasn't completed", text: "Your plan hasn't changed. You can try again when you're ready." },
    signed_out: { icon: Clock, title: "Sign in to see your payment", text: "Use the account you chose the plan with." },
    missing: { icon: XCircle, title: "We can't find that payment", text: "Make sure you're signed in to the right account, or check your billing page." },
  };
  const { icon: Icon, spin, title, text } = views[status];
  return (
    <main className="min-h-screen grid place-items-center p-6">
      <div className="card-elevated p-8 max-w-md w-full text-center" data-testid="payment-success">
        <Icon aria-hidden="true" className={`w-9 h-9 mx-auto mb-3 ${status === "paid" ? "text-primary" : "text-muted-foreground"} ${spin ? "animate-spin" : ""}`} />
        <div role="status">
          <h1 ref={heading} tabIndex={-1} className="font-serif text-2xl mb-2 outline-none">{title}</h1>
          <p className="text-sm text-muted-foreground break-words">{text}</p>
          {offline && ["polling", "slow"].includes(status) && <p className="text-sm mt-3">We can't reach Syllo right now. We'll try again when you're back online.</p>}
        </div>
        <div className="mt-5 space-y-2">
          {status === "paid" && <Link to="/today" className="btn btn-primary w-full" data-testid="payment-success-continue">Start studying</Link>}
          {["slow", "timeout"].includes(status) && <button className="btn btn-primary w-full" onClick={() => setRound(value => value + 1)}>Check again</button>}
          {status === "failed" && <Link to="/upgrade" className="btn btn-primary w-full">Back to plans</Link>}
          {status === "signed_out" && <Link to={withNext("/login", "/billing")} className="btn btn-primary w-full">Sign in</Link>}
          {["paid", "slow", "timeout", "missing"].includes(status) && <Link to="/billing" className="btn btn-outline w-full">Go to billing</Link>}
        </div>
      </div>
    </main>
  );
}

export function PaymentCancel() {
  return (
    <main className="min-h-screen grid place-items-center p-6">
      <div className="card-elevated p-8 max-w-md w-full text-center" data-testid="payment-cancel">
        <XCircle aria-hidden="true" className="w-10 h-10 mx-auto mb-3 text-muted-foreground" />
        <h1 className="font-serif text-2xl mb-2">Checkout closed</h1>
        <p className="text-sm text-muted-foreground mb-4">Your plan hasn't changed. If you think you've paid, check your billing page before trying again.</p>
        <div className="space-y-2">
          <Link to="/billing" className="btn btn-primary w-full">Go to billing</Link>
          <Link to="/upgrade" className="btn btn-outline w-full">Back to plans</Link>
        </div>
      </div>
    </main>
  );
}
