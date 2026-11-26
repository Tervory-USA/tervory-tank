import type { ControlSeen } from "../../edge/unavailable";
import type { FounderView } from "./view";
import { count, money, passedSkills, sparkPoints } from "./values";

/** The same figures and rows the panel shows, kept for its approved unavailable state. */
export function lastSeen(view: FounderView): ControlSeen {
  const { signups, paying, activity: work } = view;
  const spark = (days: { value: number }[]) => sparkPoints(days.map(day => day.value));
  const skills = passedSkills(view.data.skills!).length;
  const items = [
    ...(skills > 0 ? [{ text: `${skills} skills passed their tests`, actions: ["Approve all"] }] : []),
    ...view.models.map(row => ({ text: `Cheaper model proven for ${row.taskLabel} · saves $${count(Math.round(row.monthlySaving))}/mo`, actions: ["Switch", "Later"] })),
    ...(view.checks > 0 ? [{ text: `Daily check: ${view.checks} examples`, actions: ["Start"] }] : []),
  ];
  return { screen: "/control", metrics: [
    { label: "Sign-ups", value: count(signups.total), note: `+${signups.thisWeek} this week`, points: spark(signups.days) },
    { label: "Paying clients", value: count(paying.total), note: `+${paying.thisWeek} this week`, points: spark(paying.days) },
    { label: "Work done today", value: count(work.delivered), note: `${work.codePercent}% by code, no model`, points: spark(work.work) },
    { label: "Spent this month", value: money(work.spent), note: "", points: spark(work.spend) },
  ], needs: { total: items.length, items } };
}
