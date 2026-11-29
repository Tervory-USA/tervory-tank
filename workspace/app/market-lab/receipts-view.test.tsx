import {test} from 'node:test';
import assert from 'node:assert/strict';
import {renderToStaticMarkup as render} from 'react-dom/server';
import {ReceiptsView} from './receipts-view';
test('day zero retains headers and renders no fabricated receipts',()=>{
 const html=render(<ReceiptsView rows={[]}/>);
 assert.match(html,/Cost and would have cost/);assert.match(html,/No receipts yet/);assert.match(html,/Refresh feeds/);
 assert.ok(!html.includes('<td>')&&!html.includes('$0.00000000'));
});
test('actual zero cost and unknown comparison remain distinct',()=>{
 const html=render(<ReceiptsView rows={[{id:'placeholder',operation:'ask',made_at:'2026-11-06T00:00:00Z',cost:0,would_have_cost:null,baseline_model:null,comparison_status:'unpriced',cache_hit:true}]}/>);
 assert.match(html,/\$0\.00000000/);assert.match(html,/<td>—<\/td>/);assert.match(html,/Cache/);
});
