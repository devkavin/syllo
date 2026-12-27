import React, { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { formatError, http } from "@/lib/api";

function Card({ title, intro, children, ...form }) {
  return (
    <div className="min-h-screen bg-background text-foreground grid place-items-center p-4">
      <form className="card p-8 w-full max-w-sm space-y-4 fade-in" {...form}>
        <div className="text-center mb-2">
          <h1 className="font-serif text-2xl">{title}</h1>
          <p className="text-muted-foreground text-sm mt-1">{intro}</p>
        </div>
        {children}
        <div className="text-center text-sm text-muted-foreground">
          <Link to="/login" className="text-foreground action-link">Back to sign in</Link>
        </div>
      </form>
    </div>
  );
}

export function ForgotPassword() {
  const [email, setEmail] = useState("");
  const [state, setState] = useState("idle");
  const [err, setErr] = useState("");

  const submit = async (e) => {
    e.preventDefault();
    setState("busy"); setErr("");
    try { await http.post("/auth/password/forgot", { email }); setState("sent"); }
    catch (error) { setErr(formatError(error)); setState("idle"); }
  };

  if (state === "sent") return (
    <Card title="Check your email" intro={`If ${email} has a Syllo account, a reset link is on its way. It works for 30 minutes. Check your spam folder too.`} />
  );
  return (
    <Card title="Reset your password" intro="We'll email you a link to choose a new one." onSubmit={submit}>
      <div>
        <label className="text-xs text-muted-foreground" htmlFor="forgot-email">Email</label>
        <input id="forgot-email" type="email" autoComplete="email" className="input mt-1" value={email} onChange={(e) => setEmail(e.target.value)} required />
      </div>
      {err && <div role="alert" className="text-destructive text-sm">{err}</div>}
      <button className="btn btn-primary w-full" disabled={state === "busy"}>{state === "busy" ? "Sending" : "Send reset link"}</button>
    </Card>
  );
}

export function ResetPassword() {
  const nav = useNavigate();
  const { resetPassword } = useAuth();
  const [token] = useState(() => window.location.hash.slice(1));
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  // Keep the one-time link out of the address bar and history.
  useEffect(() => { if (token) window.history.replaceState(window.history.state, "", window.location.pathname); }, [token]);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setErr("");
    try { await resetPassword(token, password); nav("/today", { replace: true }); }
    catch (error) { setErr(formatError(error)); setBusy(false); }
  };

  if (!token) return (
    <Card title="This link isn't complete" intro="Open the link from your email again, or ask for a new one.">
      <Link to="/forgot-password" className="btn btn-primary w-full">Get a new link</Link>
    </Card>
  );
  return (
    <Card title="Choose a new password" intro="This signs you out on your other devices." onSubmit={submit}>
      <div>
        <label className="text-xs text-muted-foreground" htmlFor="new-password">New password (8 or more characters)</label>
        <input id="new-password" type="password" autoComplete="new-password" minLength={8} maxLength={128} className="input mt-1" value={password} onChange={(e) => setPassword(e.target.value)} required />
      </div>
      {err && <div role="alert" className="text-destructive text-sm">{err} <Link to="/forgot-password" className="action-link">Get a new link</Link></div>}
      <button className="btn btn-primary w-full" disabled={busy}>{busy ? "Saving" : "Save and sign in"}</button>
    </Card>
  );
}
