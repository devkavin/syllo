import React, { useEffect, useRef, useState } from "react";
import Modal from "@/components/Modal";
import { billingError, changePlan, formatDate, formatMoney, previewPlanChange } from "@/lib/billing";

export default function ChangePlanDialog({ plan, currentName, refillAt, onClose, onChanged }) {
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [settled, setSettled] = useState(false);
  const started = useRef(false);

  useEffect(() => {
    let active = true;
    previewPlanChange(plan.id)
      .then(data => { if (active) setPreview(data); })
      .catch(e => { if (active) setError(billingError(e, "We couldn't work out the cost, so nothing has changed. Please try again.")); });
    return () => { active = false; };
  }, [plan.id]);

  const confirm = async () => {
    if (started.current) return;
    started.current = true;
    setBusy(true); setError("");
    try { onChanged(await changePlan(plan.id, preview)); }
    catch (e) {
      setError(billingError(e, "We're not sure the change went through. Check your billing page before trying again."));
      setBusy(false); setSettled(true);  // The quoted cost may no longer hold, so start over.
    }
  };

  const due = preview && formatMoney(preview.due_now, preview.currency);
  const next = preview && formatMoney(preview.next_amount, preview.currency);
  const date = preview && formatDate(preview.next_payment_at);
  return <Modal title={`Change to ${plan.name}?`} onClose={() => { if (!busy) onClose(); }}>
    <div className="space-y-4 text-sm" aria-live="polite">
      {!preview && !error && <p role="status">Working out the cost…</p>}
      {preview && !settled && (preview.upgrade ? <>
        <p>You'll pay <strong>{due}</strong> today, including any tax. That covers the rest of this billing period, minus what you've already paid.{next && date && ` From ${date}, you'll pay ${next} a month.`}</p>
        <p className="text-muted-foreground">You've used {preview.helps_used} helps this month. Once the payment is confirmed you'll have {preview.helps_after} left until {formatDate(refillAt)}.{preview.monthly_helps > preview.helps_after + preview.helps_used && ` You'll get the full ${preview.monthly_helps} a month${date ? ` from ${date}` : " from your next payment"}.`}</p>
      </> : plan.name === currentName ? <p>You'll stay on {currentName}, and your planned change will be cancelled. You won't pay anything today.{next && date && ` Your next payment is ${next} on ${date}.`}</p>
        : <p>You won't pay anything today. You'll keep {currentName} until {date}, then move to {plan.name}{next && ` for ${next} a month`}.</p>)}
      {error && <p role="alert" className="text-destructive">{error}</p>}
      <div className="flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
        <button type="button" className="btn btn-outline" onClick={onClose} disabled={busy}>{settled || (error && !preview) ? "Close" : "Not now"}</button>
        {preview && !settled && <button type="button" className="btn btn-primary" onClick={confirm} disabled={busy}>
          {busy ? "Changing your plan…" : preview.upgrade ? `Pay ${due} and change` : "Change plan"}
        </button>}
      </div>
    </div>
  </Modal>;
}
