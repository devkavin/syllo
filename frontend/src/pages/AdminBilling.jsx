import React, { useEffect, useState } from "react";
import { http } from "@/lib/api";
import { formatDate, formatMoney } from "@/lib/billing";

const TABS = [["all", "All"], ["paying", "Paying"], ["failed", "Payment failed"], ["ending", "Ending"], ["ended", "Ended"]];
const LABEL = Object.fromEntries(TABS);

export default function AdminBilling() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [tab, setTab] = useState("all");
  const [busy, setBusy] = useState("");

  const load = async (userId = "") => {
    setError(""); setBusy(userId || "all");
    try { setData((userId ? await http.post(`/admin/billing/${userId}/refresh`, {}) : await http.get("/admin/billing")).data); }
    catch (e) { setError(e?.response?.status === 403 ? "Only the owner can open this page." : "Billing didn't load. Try again."); }
    finally { setBusy(""); }
  };
  useEffect(() => { void load(); }, []);

  const rows = (data?.rows || []).filter(row => tab === "all" || row.category === tab);
  return <div className="space-y-6" data-testid="admin-billing">
    <div className="page-header"><div className="space-y-2"><div className="section-title">Owner</div><h1 className="page-title">Billing</h1><p className="text-muted-foreground">Who has paid, whose payment failed, and who cancelled.</p></div>
      <button className="btn btn-outline" onClick={() => load()} disabled={!!busy}>Reload</button></div>
    {error && <p role="alert" className="text-destructive">{error}</p>}
    {!data && !error && <p role="status">Loading billing…</p>}
    {data && <>
      <div className="segmented-control" role="group" aria-label="Filter by status">
        {TABS.map(([id, label]) => <button key={id} className="segment" aria-pressed={tab === id} onClick={() => setTab(id)}>{label} ({id === "all" ? data.rows.length : data.counts[id]})</button>)}
      </div>
      {rows.length === 0 ? <p className="text-sm text-muted-foreground">{data.rows.length ? "Nobody here right now." : "No paid plans yet."}</p> :
        <div className="card p-4 overflow-x-auto"><table className="w-full min-w-[46rem] text-sm [overflow-wrap:normal]">
          <thead><tr className="text-left text-xs text-muted-foreground"><th className="py-2 pr-4">Student</th><th className="py-2 pr-4">Plan</th><th className="py-2 pr-4">Status</th><th className="py-2 pr-4">Last payment</th><th className="py-2 pr-4">Next payment or end date</th><th className="py-2"><span className="sr-only">Actions</span></th></tr></thead>
          <tbody>{rows.map(row => <tr key={row.subscription_id || row.user_id} className="border-t border-border align-top">
            <td className="py-3 pr-4"><div className="font-medium">{row.name}</div><div className="text-xs text-muted-foreground [overflow-wrap:anywhere]">{row.email}</div></td>
            <td className="py-3 pr-4">{row.plan}</td>
            <td className="py-3 pr-4"><span className="badge">{row.status === "paused" ? "Paused" : LABEL[row.category]}</span>
              {row.category !== "ended" && <div className="text-xs mt-1">{row.has_access ? "Has paid access" : "No paid access"}</div>}
              {row.notes.map(note => <div key={note} className="text-xs mt-1 text-destructive">{note}</div>)}</td>
            <td className="py-3 pr-4">{row.last_payment ? `${formatMoney(row.last_payment.amount, row.last_payment.currency)}, ${formatDate(row.last_payment.date)}` : "None"}
              {row.failure && <div className="text-xs mt-1">Failed {formatDate(row.failure.date)}{row.failure.code && ` (${row.failure.code.replaceAll("_", " ")})`}</div>}</td>
            <td className="py-3 pr-4">{formatDate(row.next_payment_at || row.ends_at) || "None"}</td>
            <td className="py-3"><button className="action-link" disabled={!!busy} onClick={() => load(row.user_id)} aria-label={`Check Paddle for ${row.name}`}>{busy === row.user_id ? "Checking…" : "Check Paddle"}</button>
              {row.subscription_id && <a className="action-link" target="_blank" rel="noopener noreferrer" href={`https://sandbox-vendors.paddle.com/subscriptions-v2/${row.subscription_id}`}>Open in Paddle</a>}</td>
          </tr>)}</tbody>
        </table></div>}
      {data.limit_reached && <p className="text-sm">Showing the 500 most recently updated plans.</p>}
      {data.problems.length > 0 && <section className="card p-4 space-y-2"><h2 className="font-semibold">Messages from Paddle we couldn't use</h2>
        <ul className="text-sm space-y-1">{data.problems.map(item => <li key={item.event_id}>{formatDate(item.date)}: {item.detail} ({item.type}, {item.entity_id})</li>)}</ul></section>}
      <p className="text-sm text-muted-foreground">Make refunds in Paddle. They show here once Paddle confirms them.</p>
    </>}
  </div>;
}
