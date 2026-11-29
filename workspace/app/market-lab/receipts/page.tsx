import {activeTenant} from '@/lib/tenant';
import {redirect} from 'next/navigation';
import {H7Shell} from '../h7-shell';
import {readH7} from '../h7-load';
import {ReceiptsView,type Receipt} from '../receipts-view';
import '../h7.css';
export const dynamic='force-dynamic';
export const metadata={title:'Market Lab · Tervory'};
export default async function Page(){
  const tenant=await activeTenant();if(!tenant)redirect('/onboarding');
  let rows:Receipt[]=[],error=false;
  try{rows=await readH7<Receipt>(tenant,'receipts');}catch{error=true;}
  return <H7Shell><ReceiptsView rows={rows} error={error}/></H7Shell>;
}
