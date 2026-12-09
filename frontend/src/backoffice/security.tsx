// Sensitive settings that one admin asks for and a second admin approves, plus the cautions every
// administrator sees on their dashboard for 24 hours (and also gets by email).
import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Mail, ShieldAlert, XCircle } from "lucide-react";
import { api } from "../api";
import type { Ctx } from "./BackOffice";
import { errorText, toast } from "./ui";
import { confirmDialog, formDialog } from "../Dialog";

type Change = { id: number; status: string; status_label: string; current_text: string; proposed_text: string;
  proposed: { allow_any: boolean; allowed_domains: string[] }; reason: string; requested_by: string; requested_at: string;
  decided_by: string; decided_at: string | null; decision_note: string; expires_at: string; mine: boolean; outside_count: number | null };
type State = { allow_any: boolean; allowed_domains: string[]; text: string; changed_by: string; approved_by: string;
  changed_at: string | null; pending: Change | null; history: Change[]; users_outside: string[];
  can_request: boolean; can_decide: boolean; org_admins: number };

const when = (iso?: string | null) => (iso ? new Date(iso).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "");

/** Users & roles: "Allow users with any email domain" checkbox, the allowed list, and the approval flow. */
export function EmailDomainCard({ ctx }: { ctx: Ctx }) {
  const [s, setS] = useState<State | null>(null);
  const [editing, setEditing] = useState(false);
  const [allowAny, setAllowAny] = useState(true);
  const [domains, setDomains] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const load = () => api<State>("/security/email-policy/", { branch: null }).then(setS).catch(() => setS(null));
  useEffect(() => { load(); }, []);
  if (!s) return null;

  function start() {
    setAllowAny(s!.allow_any); setDomains(s!.allowed_domains.join(", ")); setReason(""); setEditing(true);
  }
  async function submit() {
    if (!(await confirmDialog({ title: "Ask for this change?", confirmLabel: "Send for approval",
      message: "Another organization admin must approve it before it takes effect. Every administrator is warned on their dashboard for 24 hours and by email." }))) return;
    setBusy(true);
    try {
      setS(await api<State>("/security/email-policy/", { branch: null, body: {
        allow_any: allowAny, allowed_domains: domains, reason } }));
      setEditing(false); toast("Sent for approval. Administrators have been warned.", "success"); noticesChanged();
    } catch (e) { toast(errorText(e), "error"); } finally { setBusy(false); }
  }
  async function act(c: Change, action: "approve" | "reject" | "cancel") {
    let note = "";
    if (action === "cancel") {
      if (!(await confirmDialog({ title: "Cancel your request?", confirmLabel: "Cancel request", message: "Nothing changes. Administrators are told it was cancelled." }))) return;
    } else {
      const v = await formDialog({ title: action === "approve" ? "Approve this change?" : "Reject this change?",
        confirmLabel: action === "approve" ? "Approve and apply" : "Reject", icon: action === "approve" ? <CheckCircle2 size={26} /> : <XCircle size={26} />,
        message: `${c.requested_by} asked for: ${c.proposed_text}. Reason: ${c.reason}` +
          (c.outside_count ? ` ${c.outside_count} existing user(s) are outside the new rule (they keep their accounts, but their email can't be changed to another outside domain).` : ""),
        fields: [{ name: "note", label: action === "approve" ? "Note (optional)" : "Why are you rejecting it?", required: action === "reject" }] });
      if (!v) return;
      note = v.note;
    }
    try {
      setS(await api<State>(`/security/changes/${c.id}/${action}/`, { branch: null, body: { note } }));
      toast(action === "approve" ? "Approved. The new rule is in force." : action === "reject" ? "Rejected." : "Request cancelled.", "success");
      noticesChanged();
    } catch (e) { toast(errorText(e), "error"); }
  }

  const p = s.pending;
  const isOrgAdmin = ctx.canOrg("org.admin");
  return (
    <section className="card domain-card">
      <div className="card-head">
        <h3 style={{ margin: 0 }}><ShieldAlert size={18} style={{ verticalAlign: -3 }} /> Email domains for user accounts</h3>
        {s.can_request && !editing && <button onClick={start}>Change…</button>}
      </div>
      <label className="check" style={{ opacity: .9 }}>
        <input type="checkbox" checked={s.allow_any} disabled aria-describedby="domain-rule" />
        Allow users with any email domain
      </label>
      <p id="domain-rule" className="muted" style={{ margin: 0 }}>
        {s.allow_any ? "Any email address can be given to a user." : <>Only: {s.allowed_domains.map((d) => <span key={d} className="tag">{d}</span>)}</>}
        {s.changed_by && <> · set by {s.changed_by}, approved by {s.approved_by} {when(s.changed_at)}</>}
      </p>
      {!s.allow_any && s.users_outside.length > 0 &&
        <p className="warn" style={{ margin: 0, fontSize: ".88rem" }}><AlertTriangle size={14} style={{ verticalAlign: -2 }} /> {s.users_outside.length} existing user(s) have an email outside the rule: {s.users_outside.slice(0, 6).join(", ")}{s.users_outside.length > 6 ? "…" : ""}</p>}

      {editing && (
        <div className="domain-edit">
          <label className="check"><input type="checkbox" checked={allowAny} onChange={(e) => setAllowAny(e.target.checked)} />
            Allow users with any email domain</label>
          {!allowAny && <label>Allowed domains <small className="muted">(comma or new line; *.example.com also allows its subdomains)</small>
            <textarea rows={2} value={domains} onChange={(e) => setDomains(e.target.value)} placeholder="adenshop.mw, *.adenshop.mw" /></label>}
          <label>Reason <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Why is this change needed?" /></label>
          <p className="muted" style={{ margin: 0, fontSize: ".85rem" }}><Mail size={13} style={{ verticalAlign: -2 }} /> A second organization admin must approve this.
            All administrators see a caution on their dashboard for 24 hours and get an email.
            {s.org_admins < 2 && <b className="warn"> There is only one organization admin, so nobody can approve it yet.</b>}</p>
          <div className="actions">
            <button className="primary" disabled={busy || reason.trim().length < 5 || (!allowAny && !domains.trim())} onClick={submit}>Send for approval</button>
            <button className="ghost-btn" onClick={() => setEditing(false)}>Cancel</button>
          </div>
        </div>
      )}

      {p && (
        <div className="pending-box">
          <b>Waiting for approval:</b> {p.proposed_text}
          <div className="muted" style={{ fontSize: ".85rem" }}>Asked by {p.requested_by} {when(p.requested_at)} · reason: {p.reason} · lapses {when(p.expires_at)}
            {p.outside_count ? ` · ${p.outside_count} existing user(s) would be outside it` : ""}</div>
          <div className="actions" style={{ marginTop: 8 }}>
            {s.can_decide && <><button className="primary" onClick={() => act(p, "approve")}>Approve</button>
              <button onClick={() => act(p, "reject")}>Reject</button></>}
            {p.mine && <button className="ghost-btn" onClick={() => act(p, "cancel")}>Cancel my request</button>}
            {!s.can_decide && !p.mine && isOrgAdmin && <span className="muted">Another organization admin decides this.</span>}
            {p.mine && <span className="muted">Another organization admin must approve it.</span>}
          </div>
        </div>
      )}

      {s.history.length > 0 && (
        <details>
          <summary className="muted">Earlier changes ({s.history.length})</summary>
          <table className="grid-table" style={{ marginTop: 8 }}>
            <thead><tr><th>Asked</th><th>Change</th><th>By</th><th>Decision</th></tr></thead>
            <tbody>{s.history.map((c) => (
              <tr key={c.id}><td>{when(c.requested_at)}</td><td>{c.proposed_text}<div className="muted" style={{ fontSize: ".8rem" }}>{c.reason}</div></td>
                <td>{c.requested_by}</td>
                <td><span className={`tag ${c.status === "approved" ? "status-received" : c.status === "rejected" ? "warn" : ""}`}>{c.status_label}</span>
                  {c.decided_by && <div className="muted" style={{ fontSize: ".8rem" }}>{c.decided_by} {when(c.decided_at)}{c.decision_note && ` · ${c.decision_note}`}</div>}</td></tr>
            ))}</tbody>
          </table>
        </details>
      )}
    </section>
  );
}

// ---- cautions on administrators' dashboards ---------------------------------------------------------
type Notice = { id: number; level: string; title: string; body: string; created_at: string; expires_at: string; emailed_to: number };
const listeners = new Set<() => void>();
export const noticesChanged = () => listeners.forEach((f) => f());

/** Shown at the top of every back-office page for administrators until the caution is 24 hours old. */
export function AdminNotices({ ctx }: { ctx: Ctx }) {
  const [rows, setRows] = useState<Notice[]>([]);
  const admin = ctx.canOrg("org.admin") || ctx.me.branches.some((b) => b.permissions.includes("branch.admin"));
  useEffect(() => {
    if (!admin) return;
    const load = () => api<Notice[]>("/admin-notices/", { branch: null }).then(setRows).catch(() => {});
    load();
    listeners.add(load);
    const id = setInterval(load, 60_000);
    return () => { listeners.delete(load); clearInterval(id); };
  }, [admin]);
  const shown = rows;
  if (!shown.length) return null;
  return (
    <div className="admin-notices" role="region" aria-label="Cautions for administrators">
      {shown.map((n) => (
        <div key={n.id} className={`admin-notice ${n.level}`} role="alert">
          <AlertTriangle size={18} aria-hidden />
          <div>
            <b>{n.title}</b>
            <div className="notice-body">{n.body}</div>
            <small className="muted">{when(n.created_at)} · shown to all administrators until {when(n.expires_at)}
              {n.emailed_to > 0 && ` · emailed to ${n.emailed_to} administrator(s)`}</small>
          </div>
        </div>
      ))}
    </div>
  );
}
