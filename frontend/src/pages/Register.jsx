import React, { useEffect, useState } from "react";
import { useNavigate, useSearchParams, Link } from "react-router-dom";
import { useAuth } from "@/lib/auth";
import { formatError } from "@/lib/api";
import { Gift } from "lucide-react";
import { chosenPlan, safeNext, withNext } from "@/lib/nextPath";
import AppearancePicker from "@/components/AppearancePicker";

export default function Register() {
  const nav = useNavigate();
  const [sp] = useSearchParams();
  const next = safeNext(sp.get("next"));
  const plan = chosenPlan(next);
  const { register } = useAuth();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [referral, setReferral] = useState(sp.get("ref") || "");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setErr("");
    try {
      await register(email, password, name, referral || undefined);
      nav(next || "/today");
    } catch (e) { setErr(formatError(e)); } finally { setBusy(false); }
  };
  return (
    <div className="min-h-screen bg-background text-foreground grid place-items-center p-4">
      <form onSubmit={submit} className="card p-8 w-full max-w-sm space-y-4 fade-in" data-testid="register-form">
        <AppearancePicker />
        <div className="text-center mb-2">
          <img src="/branding/syllo-logo.png" alt="Syllo — Your Genius Buddy" width="640" height="640" className="w-40 h-40 mx-auto rounded-xl object-contain" />
          <h1 className="font-serif text-2xl mt-3">Make it yours</h1>
          <p className="text-muted-foreground text-sm mt-1">{plan ? `Create your account to continue with ${plan}.` : "A quiet space to study. Just for you."}</p>
        </div>
        <div>
          <label className="text-xs text-muted-foreground" htmlFor="register-field-1">Name</label>
          <input id="register-field-1" autoComplete="name" className="input mt-1" value={name} onChange={(e) => setName(e.target.value)} required data-testid="register-name" />
        </div>
        <div>
          <label className="text-xs text-muted-foreground" htmlFor="register-field-2">Email</label>
          <input id="register-field-2" autoComplete="email" className="input mt-1" value={email} onChange={(e) => setEmail(e.target.value)} type="email" required data-testid="register-email" />
        </div>
        <div>
          <label className="text-xs text-muted-foreground" htmlFor="register-field-3">Password</label>
          <input id="register-field-3" autoComplete="new-password" className="input mt-1" value={password} onChange={(e) => setPassword(e.target.value)} type="password" minLength={8} required data-testid="register-password" />
        </div>
        <div>
          <label htmlFor="register-referral" className="field-label inline-flex items-center gap-1"><Gift className="w-4 h-4" /> Friend code (optional)</label>
          <input
            id="register-referral"
            className="input mt-1 uppercase!"
            value={referral}
            onChange={(e) => setReferral(e.target.value)}
            placeholder="8 characters"
            maxLength={12}
            data-testid="register-referral"
          />
          {referral && <div className="text-xs text-muted-foreground mt-1">A valid friend code adds 10 bonus study helps. Monthly invite limits and balance caps apply.</div>}
        </div>
        {err && <div className="text-destructive text-sm">{err}</div>}
        <p className="text-[11px] leading-relaxed text-muted-foreground text-center">
          By creating an account or continuing with Google, you agree to the <Link to="/terms" className="text-foreground underline">Terms of Service</Link> and <Link to="/privacy" className="text-foreground underline">Privacy Policy</Link>. If you are under 16, you confirm that you have permission from a parent or legal guardian.
        </p>
        <button className="btn btn-primary w-full" disabled={busy} data-testid="register-submit">
          {busy ? "Creating" : "Create account"}
        </button>
        <div className="relative py-2">
          <div className="absolute inset-0 flex items-center"><div className="w-full border-t border-border" /></div>
          <div className="relative flex justify-center"><span className="bg-card px-2 text-xs text-muted-foreground">or</span></div>
        </div>
        <a href={`/api/auth/google/start?client=web&return_to=${encodeURIComponent(next || "/today")}${referral ? `&ref=${encodeURIComponent(referral)}` : ""}`} className="btn btn-outline w-full" data-testid="register-google">
          Continue with Google
        </a>
        <div className="text-center text-sm text-muted-foreground">
          Already have an account? <Link to={withNext("/login", next)} className="text-foreground action-link" data-testid="link-login">Sign in</Link>
        </div>
        <div className="text-center text-xs text-muted-foreground">
          <Link to="/pricing" className="hover:text-foreground action-link">View plans</Link>
        </div>
      </form>
    </div>
  );
}
