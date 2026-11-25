/** Forward paging only. Tenant and actor identity remain server-owned. */
export function workspacePageQuery(request: Request): string {
  const input = new URL(request.url).searchParams;
  const query = new URLSearchParams();
  for (const name of ["cursor", "limit"]) {
    const value = input.get(name);
    if (value !== null) query.set(name, value);
  }
  return query.size ? `?${query}` : "";
}
