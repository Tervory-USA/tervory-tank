import React from "react";
import { createRoot } from "react-dom/client";
import { Registration } from "../../../workspace/app/sign-up/registration";
import { Selection } from "../../../workspace/app/onboarding/client/selection";
import type { RegistrationWording } from "../../../workspace/app/sign-up/wording";

declare global {
  interface Window { wording: RegistrationWording & Record<string, string>; }
}

async function render() {
  const root = createRoot(document.getElementById("root")!);
  if (location.pathname === "/sign-up") {
    root.render(<main><Registration words={window.wording} /></main>);
  } else {
    const response = await fetch("/api/workspace/signon/products");
    if (!response.ok) throw Error("signon");
    root.render(<Selection catalogue={await response.json()} words={window.wording} termsUrl="/terms"
      organisation={<p>{window.wording.organisation}</p>} />);
  }
}
void render();
