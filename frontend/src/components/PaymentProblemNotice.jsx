import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useUsage } from "@/lib/usage";

const KEY = "syllo.paymentNoticeDismissed";

export default function PaymentProblemNotice() {
  const usage = useUsage()?.usage;
  const problem = usage?.payment_problem;
  const [dismissed, setDismissed] = useState(() => {
    try { return sessionStorage.getItem(KEY) === "1"; } catch { return false; }
  });
  const solved = Boolean(usage) && !problem;
  useEffect(() => {
    if (!solved) return;
    setDismissed(false);  // So a later problem is shown again.
    try { sessionStorage.removeItem(KEY); } catch { /* Nothing was stored. */ }
  }, [solved]);
  if (!problem || dismissed) return null;
  const dismiss = () => {
    setDismissed(true);
    try { sessionStorage.setItem(KEY, "1"); } catch { /* Still dismiss for this page. */ }
  };
  return <section aria-label="Payment problem" className="notice mb-6">
    <p className="flex-1">Your last payment didn't go through. Update your card to {problem.has_access ? "keep" : "get"} {problem.plan}{problem.has_access ? "" : " back"}.</p>
    <Link to="/billing" className="btn btn-primary">Update card</Link>
    <button type="button" className="btn btn-ghost" onClick={dismiss}>Dismiss</button>
  </section>;
}
