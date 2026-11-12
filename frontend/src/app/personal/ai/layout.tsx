import { SignedInOnly } from "@/components/auth/SignedInOnly";

export default function PersonalAiLayout({ children }: { children: React.ReactNode }) {
  return <SignedInOnly>{children}</SignedInOnly>;
}
