import { SignedInOnly } from "@/components/auth/SignedInOnly";

export default function AssistantLayout({ children }: { children: React.ReactNode }) {
  return <SignedInOnly>{children}</SignedInOnly>;
}
