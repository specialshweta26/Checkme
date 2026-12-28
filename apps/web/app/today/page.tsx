import { redirect } from "next/navigation";

/** The Daily Digest used to be called Today; old links and saved reminders still open it (the #part of the link is kept). */
export default function Today() {
  redirect("/digest");
}
