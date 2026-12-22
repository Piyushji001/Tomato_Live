import { KeyRound, LayoutDashboard, LockKeyhole } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useSession } from "../lib/session";
import { Button, ButtonLink, Card, ErrorNote, Input, Label } from "./ui";

/** Admin sign-in (the account from ADMIN_EMAIL / ADMIN_PASSWORD). Shows the signed-in state once logged in. */
export function AdminLogin({ showDashboardLink = true }: { showDashboardLink?: boolean }) {
  const { admin, loginAdmin, logoutAdmin } = useSession();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  if (admin) {
    return (
      <Card title="Ops access" icon={LockKeyhole}>
        <p className="text-sm text-slate-600">
          Signed in as <span className="font-medium text-slate-900">{admin.email}</span>
        </p>
        <div className="mt-4 flex gap-2">
          {showDashboardLink && (
            <ButtonLink to="/ops" variant="primary" size="sm" icon={LayoutDashboard}>
              Open dashboard
            </ButtonLink>
          )}
          <Button size="sm" variant="ghost" onClick={logoutAdmin}>
            Sign out
          </Button>
        </div>
      </Card>
    );
  }

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await loginAdmin(email, password);
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card title="Ops sign in" subtitle="Admin account from ADMIN_EMAIL / ADMIN_PASSWORD" icon={KeyRound}>
      <form onSubmit={submit} className="space-y-3">
        <div>
          <Label htmlFor="email">Email</Label>
          <Input id="email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required />
        </div>
        <div>
          <Label htmlFor="password">Password</Label>
          <Input
            id="password"
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </div>
        <ErrorNote error={error} />
        <Button type="submit" variant="secondary" loading={busy} className="w-full">
          Sign in
        </Button>
      </form>
    </Card>
  );
}
