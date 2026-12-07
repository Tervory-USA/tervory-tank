import { currentUser } from "@/lib/trigger-signin";
import { redirect } from "next/navigation";
import { activeTenant } from "@/lib/tenant";
import { readClientDashboard, type DashboardRead } from "@/lib/tank";
import "./control/dashboard.css";
import "./dashboard.css";
import { DashboardGreeting } from "./dashboard-greeting";
import { SavingsLive } from "./tank/proof/savings-set";
import { readClientSavings, readClientSavingsRows, readSavingsRevision } from "./tank/proof/savings-actions";
import { clientMeasurements, requiredDashboardText } from "./dashboard-values";
import { edgeContext } from "../edge/runtime";
import { LastSeenData, UnavailableState } from "./edge-unavailable";

async function ask(form: FormData) {
  "use server";
  const request = String(form.get("request") ?? "").trim();
  if (!request) return;
  const tenant = await activeTenant();
  if (!tenant) redirect("/onboarding");
  redirect(`/chats?${new URLSearchParams({ ask: request.slice(0, 20000) })}`);
}
const team = [
  { name: "Base", slug: "base", job: "Business lists" },
  { name: "Tiger", slug: "tiger", job: "Prices" },
  { name: "Market Lab", slug: "market-lab", grant: "market_lab", job: "Market research" },
  { name: "Zenas", slug: "zenas", job: "Legal" },
];
const statuses: Record<string, string> = { queued: "Queued", running: "In progress", done: "Ready", failed: "Failed" };
async function DashboardContents() {
  const tenant = await activeTenant({ checkClientSignon: true });
  if (!tenant) redirect("/onboarding");
  if (tenant.resumeClientSignon) redirect("/onboarding/client");
  const [user, data, savings] = await Promise.all([currentUser(), readClientDashboard(tenant.tenantId), readClientSavings()]);
  const values = clientMeasurements(data, savings);
  const firstName = user?.firstName?.trim() || null;
  const organisation = requiredDashboardText(tenant.orgName);
  const saved = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 }).format(values.saved);
  return <div className="dashboard-root dash-client-root" data-node-id="12:2">
    <LastSeenData data={{ screen: "/", jobsDone: values.jobsDone.toLocaleString("en-US"), saved,
      recent: values.recent.map(job => ({ title: job.title, status: statuses[job.status] ?? "" })) }} />
    <div className="dash-client">
      <header className="dash-client-top">
        <div className="dash-client-heading">
          <DashboardGreeting firstName={firstName} />
          <p className="dash-subtitle">Ask for work, track active jobs, and review verified savings in one place.</p>
        </div>
        <span className="dash-org-pill">{organisation}</span>
      </header>
      <form className="dash-ask" action={ask}>
        <input className="dash-input" name="request" aria-label="What do you need today?" placeholder="What do you need today?" maxLength={20000} required />
        <div className="dash-ask-actions">
          <a className="dash-button" href="/data">Add a file</a>
          <button className="dash-button primary" type="submit">Go</button>
        </div>
      </form>
      <div className="dash-client-kpis">
        <section className="dash-card dash-card-hero">
          <p className="dash-label">Jobs done this month</p>
          <p className="dash-value"><a className="dashboard-source" href="/tasks">{values.jobsDone.toLocaleString("en-US")}</a></p>
          <a className="dash-card-link" href="/tasks">View task board</a>
        </section>
        <section className="dash-card dash-card-savings">
          <p className="dash-label">You saved</p>
          <p className="dash-value dash-good"><a className="savings-number" href="#your-savings">{saved}</a></p>
          <a className="dash-card-link" href="#your-savings">Open live savings report</a>
        </section>
      </div>
      <div className="dash-client-columns">
        <section className="dash-card">
          <div className="dash-card-head">
            <h2>Recent work</h2>
            <a className="dash-inline-link" href="/tasks">All tasks</a>
          </div>
          {values.recent.length ? values.recent.map(job => (
            <div className="dash-row" key={job.id}>
              <a className="dash-row-link" href={`/tasks#task-${encodeURIComponent(job.id)}`}>{job.title}</a>
              <span className={`dash-status dash-status-${job.status}`}>
                <img src={`/dashboards/client/status-dot-${job.status === "done" ? "ready" : job.status === "running" ? "in-progress" : job.status}.svg`} alt="" width="10" height="10" />
                {statuses[job.status]}
              </span>
            </div>
          )) : <p className="dash-empty">No work yet.</p>}
        </section>
        <section className="dash-card">
          <div className="dash-card-head">
            <h2>Your team</h2>
            <a className="dash-inline-link" href="/chats">Open chats</a>
          </div>
          {!team.some(member => values.grantedSquads.includes(member.grant ?? member.slug)) && <p className="dash-empty">Ask your organisation admin to enable a team member.</p>}
          <div className="dash-team">
            {team.filter(member => values.grantedSquads.includes(member.grant ?? member.slug)).map(member => (
              <a className="dash-member" key={member.slug} href={`/${member.slug}`}>
                <strong>{member.name}</strong>
                <span className="dash-note">{member.job}</span>
              </a>
            ))}
          </div>
        </section>
      </div>
      {!values.jobsDone && !values.recent.length && <p className="dash-empty dash-empty-banner">Ask for work above to fill your activity and savings.</p>}
      <div id="your-savings" className="dash-savings-report"><SavingsLive initial={savings} loadReport={readClientSavings} loadRevision={readSavingsRevision} loadRows={readClientSavingsRows}/></div>
    </div>
  </div>;
}

export default async function DashboardPage() {
  try { return await DashboardContents(); }
  catch (error) {
    if (!edgeContext() || (error && typeof error === "object" && "digest" in error)) throw error;
    return <UnavailableState screen="/" />;
  }
}
