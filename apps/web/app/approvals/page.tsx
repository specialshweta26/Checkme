import { redirect } from "next/navigation";

// Approvals are part of Needs you (docs/NEEDS_YOU.md). Old links and notifications still land in the right place.
export default function Approvals() {
  redirect("/needs?show=approvals");
}
