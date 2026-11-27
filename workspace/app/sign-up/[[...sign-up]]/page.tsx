import { Registration } from "../registration";
import { approvedRegistrationWording } from "../wording";
import { TriggerSigninButton } from "../../trigger-signin-provider";

export const dynamic = "force-dynamic";

export default function Page() {
  if (process.env.CLIENT_SIGNON_REGISTRATION_ENABLED === "true") {
    const words = approvedRegistrationWording();
    return words ? <Registration words={words} /> : <TriggerSigninButton />;
  }
  return <section><h1>Trigger sign-in</h1><p>Create your account through Trigger sign-in.</p><TriggerSigninButton register /></section>;
}
