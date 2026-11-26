import { grouping, type Analytics } from "../model";
import { consoleIdentity, zinzanTank } from "../tank";
import { AnalyticsView } from "../views";

export const dynamic = "force-dynamic";

export default async function ZinzanAnalyticsPage({ searchParams }: { searchParams: Promise<{ by?: string | string[] }> }) {
  const by = grouping((await searchParams).by);
  let data: Analytics | null = null;
  try {
    data = await zinzanTank.analytics(await consoleIdentity(), by);
  } catch {
    data = null;
  }
  return <AnalyticsView data={data} by={by} />;
}
