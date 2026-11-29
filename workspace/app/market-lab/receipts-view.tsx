import {formatRefreshed} from './format';
export type Receipt={id:string;made_at:string;operation:string;cost:number|null;would_have_cost:number|null;baseline_model:string|null;comparison_status:string;cache_hit:boolean};
const dollars=(value:number|null)=>typeof value==='number'&&Number.isFinite(value)&&value>=0?`$${value.toFixed(8)}`:'—';
export function ReceiptsView({rows,error=false}:{rows:Receipt[];error?:boolean}){
  return <><h2>Receipts</h2><section className="h7-card" style={{overflowX:'auto',minHeight:240}}>
    {error?<p role="alert">Market Lab could not read its stored sources. Try again shortly.</p>:null}
    <table><caption>Cost and would have cost</caption><thead><tr><th scope="col">Date</th><th scope="col">Task</th><th scope="col">Cost</th><th scope="col">Would have cost</th><th scope="col">Source</th></tr></thead>
    <tbody>{rows.map(row=><tr key={row.id}><td>{formatRefreshed(row.made_at)}</td><th scope="row">{row.operation}</th><td>{dollars(row.cost)}</td><td>{dollars(row.would_have_cost)}</td><td>{row.baseline_model??'—'} · {row.comparison_status==='cl100k_reference'?'Estimated':row.comparison_status==='unpriced'?'Price not set':row.comparison_status}{row.cache_hit?' · Cache':''}</td></tr>)}</tbody></table>
    {!error&&!rows.length?<p>No receipts yet. Choose Refresh feeds to start.</p>:null}
  </section></>;
}
