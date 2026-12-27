import React, { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { http } from "@/lib/api";
import { TEST_MODE_NOTE, billingError, formatMoney } from "@/lib/billing";

let scriptPromise;
export function loadPaddle() {
  if (window.Paddle) return Promise.resolve(window.Paddle);
  if (!scriptPromise) scriptPromise = new Promise((resolve, reject) => {
    const script = document.createElement("script");
    const blocked = () => { scriptPromise = null; script.remove(); reject(Object.assign(new Error("Checkout did not load"), { blocked: true })); };
    script.src = "https://cdn.paddle.com/paddle/v2/paddle.js";
    script.onload = () => window.Paddle ? resolve(window.Paddle) : blocked();
    script.onerror = blocked;
    document.head.appendChild(script);
  });
  return scriptPromise;
}

const STATES = {
  closed: ["Checkout closed", "Your plan hasn't changed. You can pick up where you left off."],
  declined: ["The payment didn't go through", "Your plan hasn't changed. Try another card, or ask your bank why it was declined."],
  blocked: ["Checkout couldn't load", "An ad blocker or a school network may be stopping it. Turn off the blocker for this page or try another network."],
  expired: ["This checkout has expired", "Choose a plan to start again."],
  none: ["No checkout to continue", "Choose a plan to get started."],
  failed: ["We couldn't open checkout", ""],
};

function summaryText({ plan, price_cents: price, intro_offer: intro }) {
  const full = formatMoney(price, "USD");
  return `${plan}: ${intro ? `${formatMoney(intro.price_cents, "USD")} a month for ${intro.months} months, then ${full} a month` : `${full} a month`}, plus any tax. Renews monthly until you cancel.`;
}

export default function Checkout() {
  const [params] = useSearchParams();
  const requested = params.get("_ptxn");
  const [state, setState] = useState("opening");
  const [error, setError] = useState("");
  const [details, setDetails] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const heading = useRef(null);
  const open = useRef(null);

  useEffect(() => {
    let active = true;
    let declined = false;
    let finished = false;
    setState("opening"); setError("");
    async function start() {
      const id = requested || (await http.get("/billing/paddle/pending")).data.transaction_id;
      if (!/^txn_[a-z0-9_]+$/.test(id || "")) { if (active) setState("none"); return; }
      const [{ data: config }, { data: payment }, paddle] = await Promise.all([
        http.get("/billing/paddle/config"), http.get(`/billing/paddle/transaction/${id}`), loadPaddle(),
      ]);
      if (!active) return;
      const card = payment.kind === "card";
      const success = card ? "/billing" : `/payment/success?session_id=${id}`;
      if (["paid", "processing"].includes(payment.status)) { window.location.replace(success); return; }
      if (payment.status !== "pending") { setState("expired"); return; }
      const eventCallback = event => {
        if (!active) return;
        if (event.name === "checkout.completed") { finished = true; window.location.assign(success); }
        if (event.name === "checkout.payment.failed" || event.name === "checkout.payment.error") declined = true;
        if (event.name === "checkout.closed" && !finished) setState(declined ? "declined" : "closed");
        if (event.name === "checkout.error") { setError("Paddle couldn't open this checkout. Please try again in a moment."); setState("failed"); }
      };
      if (paddle.Initialized) paddle.Update({ eventCallback });
      else { paddle.Environment.set("sandbox"); paddle.Initialize({ token: config.token, eventCallback }); }
      setDetails(payment);
      open.current = () => {
        declined = false;
        setState("open");
        paddle.Checkout.open({ transactionId: id, settings: { displayMode: "overlay", allowLogout: false, allowDiscountRemoval: false, successUrl: `${window.location.origin}${success}` } });
      };
      open.current();
    }
    start().catch(e => {
      if (!active) return;
      if (e.blocked) { setState("blocked"); return; }
      setError(e?.response?.status === 404 ? "We can't find that checkout on this account. Choose a plan to start again." : billingError(e, "Please try again in a moment."));
      setState("failed");
    });
    return () => { active = false; window.Paddle?.Checkout?.close(); };
  }, [requested, attempt]);

  const message = STATES[state];
  useEffect(() => { if (message) heading.current?.focus(); }, [message]);

  return <section className="min-h-[60vh] grid place-items-center">
    <div className="max-w-md w-full space-y-5">
      <h1 ref={heading} tabIndex={-1} className="page-title outline-none">{message ? message[0] : "Checkout"}</h1>
      <p className="notice">{TEST_MODE_NOTE}</p>
      {details?.kind === "payment" && !message && <p className="text-sm">{summaryText(details)}</p>}
      {state === "opening" && <p role="status">Opening secure checkout…</p>}
      {state === "open" && <p role="status">{details?.kind === "card" ? "Update your card in the Paddle window." : "Finish your payment in the Paddle window. Your plan starts once we've confirmed the payment."}</p>}
      {message && <p role={state === "failed" ? "alert" : "status"}>{state === "failed" ? error : message[1]}</p>}
      <div className="flex flex-col gap-2 sm:flex-row">
        {["closed", "declined"].includes(state) && <button className="btn btn-primary" onClick={() => open.current()}>Continue checkout</button>}
        {["blocked", "failed"].includes(state) && <button className="btn btn-primary" onClick={() => setAttempt(value => value + 1)}>Try again</button>}
        {details?.kind === "card" ? <Link className="btn btn-outline" to="/billing">Back to billing</Link> : <Link className="btn btn-outline" to="/upgrade">Back to plans</Link>}
      </div>
    </div>
  </section>;
}
