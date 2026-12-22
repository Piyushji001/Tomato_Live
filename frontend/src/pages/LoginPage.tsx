import { Bike, ChefHat, LogOut, ShoppingBag, UserPlus, Users, type LucideIcon } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useNavigate, useSearchParams } from "react-router";
import { Badge, Button, ButtonLink, Card, EmptyState, ErrorNote, Input, Label, PageHeader, Select } from "../components/ui";
import { cx } from "../lib/cx";
import { randomPointNear } from "../lib/geo";
import { CITY_PRESETS, useSession, type SelectableRole } from "../lib/session";
import { useToast } from "../lib/toast";

const ROLES: { role: SelectableRole; label: string; hint: string; icon: LucideIcon }[] = [
  { role: "customer", label: "Customer", hint: "Order and track", icon: ShoppingBag },
  { role: "restaurant", label: "Restaurant", hint: "Cook and sell", icon: ChefHat },
  { role: "rider", label: "Rider", hint: "Deliver", icon: Bike },
];
const HOME_OF_ROLE = { customer: "/customer", restaurant: "/restaurant", rider: "/rider", admin: "/ops" } as const;
const LOCATION_LABEL: Record<SelectableRole, string> = {
  customer: "Delivery area",
  restaurant: "Restaurant area",
  rider: "Starting area",
};
const PLACE_WITHIN_KM = 1.5;

type Mode = "signin" | "register";

/** Real accounts through /api/auth/*. Works on any deployment, with or without demo mode. */
export function LoginPage() {
  const [params] = useSearchParams();
  const requested = ROLES.find((r) => r.role === params.get("role"))?.role ?? "customer";
  const [mode, setMode] = useState<Mode>("signin");

  return (
    <div>
      <PageHeader
        eyebrow="Accounts"
        title="Sign in or create an account"
        description="Use your own customer, restaurant or rider account. You can stay signed in as several at once and switch between them on each screen."
      />
      <div className="grid items-start gap-6 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <div role="group" aria-label="Choose an action" className="mb-5 inline-flex rounded-lg bg-slate-100 p-1">
            {(["signin", "register"] as const).map((m) => (
              <button
                key={m}
                type="button"
                aria-pressed={mode === m}
                onClick={() => setMode(m)}
                className={cx(
                  "rounded-md px-3.5 py-1.5 text-sm font-medium transition-colors focus-visible:outline-2 focus-visible:outline-brand-600",
                  mode === m ? "bg-white text-slate-900 shadow-sm" : "text-slate-600 hover:text-slate-900",
                )}
              >
                {m === "signin" ? "Sign in" : "Create account"}
              </button>
            ))}
          </div>
          {mode === "signin" ? <SignInForm /> : <RegisterForm initialRole={requested} />}
        </Card>
        <SignedInAccounts />
      </div>
    </div>
  );
}

function SignInForm() {
  const { signIn } = useSession();
  const navigate = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      navigate(HOME_OF_ROLE[await signIn(email, password)]);
    } catch (err) {
      setError(err);
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="max-w-md space-y-4">
      <div>
        <Label htmlFor="signin-email">Email</Label>
        <Input id="signin-email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required />
      </div>
      <div>
        <Label htmlFor="signin-password">Password</Label>
        <Input
          id="signin-password"
          type="password"
          autoComplete="current-password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
        />
      </div>
      <ErrorNote error={error} />
      <Button type="submit" size="lg" loading={busy} className="w-full sm:w-auto">
        Sign in
      </Button>
    </form>
  );
}

function RegisterForm({ initialRole }: { initialRole: SelectableRole }) {
  const { register } = useSession();
  const navigate = useNavigate();
  const toast = useToast();
  const [role, setRole] = useState<SelectableRole>(initialRole);
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [area, setArea] = useState(CITY_PRESETS[0].key);
  const [capacity, setCapacity] = useState(2);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const preset = CITY_PRESETS.find((p) => p.key === area) ?? CITY_PRESETS[0];
      const place = randomPointNear(preset.center, PLACE_WITHIN_KM);
      await register({ role, name: name.trim(), email, password, ...place, ...(role === "rider" ? { capacity } : {}) });
      toast.push({
        tone: "success",
        title: "Account created",
        description: role === "restaurant" ? "Add your menu so customers can order." : undefined,
      });
      navigate(HOME_OF_ROLE[role]);
    } catch (err) {
      setError(err);
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="space-y-4">
      <fieldset>
        <legend className="mb-1.5 text-xs font-medium text-slate-600">I am a</legend>
        <div className="grid grid-cols-3 gap-2 sm:gap-3">
          {ROLES.map((r) => (
            <label
              key={r.role}
              className={cx(
                "flex cursor-pointer flex-col gap-1 rounded-lg border p-3 transition-colors has-focus-visible:outline-2 has-focus-visible:outline-brand-600",
                role === r.role ? "border-brand-500 bg-brand-50/60" : "border-slate-200 hover:bg-slate-50",
              )}
            >
              <input
                type="radio"
                name="role"
                value={r.role}
                checked={role === r.role}
                onChange={() => setRole(r.role)}
                className="sr-only"
              />
              <r.icon className={cx("size-4", role === r.role ? "text-brand-600" : "text-slate-500")} aria-hidden />
              <span className="text-sm font-medium text-slate-900">{r.label}</span>
              <span className="hidden text-xs text-slate-500 sm:block">{r.hint}</span>
            </label>
          ))}
        </div>
      </fieldset>
      <div className="grid gap-4 sm:grid-cols-2">
        <div>
          <Label htmlFor="register-name">{role === "restaurant" ? "Restaurant name" : "Full name"}</Label>
          <Input id="register-name" value={name} maxLength={120} onChange={(e) => setName(e.target.value)} required />
        </div>
        <div>
          <Label htmlFor="register-area">{LOCATION_LABEL[role]}</Label>
          <Select id="register-area" value={area} onChange={(e) => setArea(e.target.value)}>
            {CITY_PRESETS.map((p) => (
              <option key={p.key} value={p.key}>
                {p.name}
              </option>
            ))}
          </Select>
        </div>
        <div>
          <Label htmlFor="register-email">Email</Label>
          <Input id="register-email" type="email" autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)} required />
        </div>
        <div>
          <Label htmlFor="register-password">Password (at least 8 characters)</Label>
          <Input
            id="register-password"
            type="password"
            autoComplete="new-password"
            minLength={8}
            maxLength={128}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            required
          />
        </div>
        {role === "rider" && (
          <div>
            <Label htmlFor="register-capacity">Orders you can carry at once</Label>
            <Input
              id="register-capacity"
              type="number"
              min={1}
              max={10}
              value={capacity}
              onChange={(e) => setCapacity(Math.max(1, Math.min(10, Number(e.target.value) || 1)))}
            />
          </div>
        )}
      </div>
      <p className="text-xs text-slate-500">Your address is set to a point within {PLACE_WITHIN_KM} km of the area centre.</p>
      <ErrorNote error={error} />
      <Button type="submit" size="lg" icon={UserPlus} loading={busy} className="w-full sm:w-auto">
        Create {role} account
      </Button>
    </form>
  );
}

function SignedInAccounts() {
  const { accounts, removeAccount } = useSession();
  return (
    <Card title="Signed in on this device" icon={Users} bodyClassName="p-0">
      {accounts.length === 0 ? (
        <EmptyState
          icon={Users}
          title="Nobody yet"
          description="Accounts you sign in to appear here. Just looking around? A demo city gives you ready-made ones."
          action={
            <ButtonLink to="/" size="sm">
              Create a demo city
            </ButtonLink>
          }
        />
      ) : (
        <ul className="divide-y divide-slate-100">
          {accounts.map((account) => (
            <li key={account.id} className="flex items-center gap-3 px-5 py-3">
              <div className="min-w-0 flex-1">
                <p className="truncate text-sm font-medium text-slate-900">{account.name}</p>
                <Badge className="mt-1 capitalize">{account.role}</Badge>
              </div>
              <Button
                variant="ghost"
                size="sm"
                icon={LogOut}
                onClick={() => removeAccount(account.id)}
                aria-label={`Sign out ${account.name}`}
              >
                Sign out
              </Button>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}
