import { randomUUID } from "node:crypto";
import { Delivery, SendLabel, Submission } from "./delivery";

export const dynamic = "force-dynamic";
export const metadata = { title: "Contact" };

export default function ContactPage() {
  return (
    <Delivery
      intro={
        <>
          <h1 className="font-heading text-[36px] leading-[1.14] tracking-[-0.025em] lg:text-[56px]">
            Contact
          </h1>
        </>
      }
    >
      <form action="/api/contact" method="post" className="grid w-full max-w-md gap-3">
        <label htmlFor="contact-name">Name</label>
        <input
          id="contact-name"
          name="name"
          type="text"
          autoComplete="name"
          required
          className="min-h-12 border border-line bg-paper px-3"
        />
        <label htmlFor="contact-email">Email</label>
        <input
          id="contact-email"
          name="email"
          type="email"
          autoComplete="email"
          required
          className="min-h-12 border border-line bg-paper px-3"
        />
        <label htmlFor="contact-message">Message</label>
        <textarea
          id="contact-message"
          name="message"
          required
          rows={5}
          className="min-h-12 border border-line bg-paper px-3 py-2"
        />
        <button
          type="submit"
          className="inline-flex min-h-12 w-full items-center bg-accent px-4 py-3 text-left text-paper"
        >
          <SendLabel />
        </button>
        <Submission id={randomUUID()} />
      </form>
    </Delivery>
  );
}
