import { useRef, useState } from "react";
import { UserRoundCog, Contact, X, ShieldCheck, Building2 } from "lucide-react";
import { admin, scope } from "./data/mockData";
import type { Portal } from "./hooks/usePortal";

interface LoginProps {
  readonly portal: Portal;
}
export function Login({ portal: p }: LoginProps) {
  const [email, select] = useState(false);
  return (
    <main className={"login " + (admin ? "developer" : "company")}>
      <section>
        <div className="brand">
          {admin ? <ShieldCheck /> : <Building2 />} فريق
        </div>
        <h1>{scope}</h1>
        <p>
          {admin ? "دخول مسؤولي المنصة فقط" : "إدارة موظفي شركتك وطلبات عملائك"}
        </p>
        <div className="methods">
          {["مفتاح الدخول", "البريد وكلمة المرور"].map((label, i) => (
            <button
              key={label}
              aria-pressed={email === Boolean(i)}
              disabled={p.busy}
              onClick={() => select(Boolean(i))}
            >
              {label}
            </button>
          ))}
        </div>
        <form
          key={String(email)}
          onSubmit={(e) => {
            e.preventDefault();
            const form = new FormData(e.currentTarget);
            if (email) p.loginPassword(Object.fromEntries(form));
            else p.login(String(form.get("key")).trim());
          }}
        >
          {email ? (
            <>
              <label>
                البريد الإلكتروني
                <input
                  type="email"
                  name="email"
                  autoComplete="username"
                  required
                  dir="ltr"
                />
              </label>
              <label>
                كلمة المرور
                <input
                  type="password"
                  name="password"
                  autoComplete="current-password"
                  required
                  dir="ltr"
                />
              </label>
            </>
          ) : (
            <label>
              مفتاح {admin ? "المطور" : "الشركة"}
              <input
                type="password"
                name="key"
                required
                dir="ltr"
                autoComplete="off"
              />
            </label>
          )}
          {p.error && <p role="alert">{p.error}</p>}
          <button className="primary" disabled={p.busy}>
            {p.busy ? "جارٍ التحقق…" : "دخول"}
          </button>
        </form>
        <small>
          أول مرة؟ استخدم المفتاح ثم اختر «حسابات الدخول» لإضافة بريد وكلمة
          مرور.
        </small>
      </section>
    </main>
  );
}

interface AccountsProps {
  readonly portal: Portal;
  readonly customers?: boolean;
}
type Account = { id: string; email: string };
export function Accounts({ portal: p, customers = false }: AccountsProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [list, setList] = useState<Account[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false);
  const path = customers
    ? "/company/customers"
    : admin
      ? "/admin/accounts"
      : "/company/accounts";
  const title = customers ? "حسابات العملاء" : "حسابات الدخول";
  async function sync(action?: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      if (action) await action();
      setList(await p.api<Account[]>(path));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button
        onClick={() => {
          dialog.current?.showModal();
          sync();
        }}
      >
        {customers ? <Contact /> : <UserRoundCog />}
        {title}
      </button>
      <dialog
        ref={dialog}
        onClose={() => dialog.current?.querySelector("form")?.reset()}
      >
        <header>
          <h2>{title}</h2>
          <button onClick={() => dialog.current?.close()} aria-label="إغلاق">
            <X />
          </button>
        </header>
        <p>
          {customers
            ? "الحساب يتيح للعميل الدخول عبر روابط موظفي شركتك ومتابعة طلباته فقط. شارك بيانات الدخول معه عبر قناة آمنة."
            : "كل حساب هنا يحصل على صلاحيات إدارة هذه اللوحة. استخدم حسابًا مستقلًا لكل مسؤول."}
        </p>
        <form
          className="fields"
          onSubmit={(e) => {
            e.preventDefault();
            const form = e.currentTarget;
            const data = Object.fromEntries(new FormData(form));
            sync(async () => {
              await p.api(path, "POST", data);
              form.reset();
            });
          }}
        >
          <label>
            البريد الإلكتروني
            <input
              required
              type="email"
              dir="ltr"
              name="email"
              maxLength={254}
            />
          </label>
          <label>
            كلمة المرور (12 حرفًا فأكثر)
            <input
              required
              type="password"
              name="password"
              autoComplete="new-password"
              minLength={12}
              maxLength={256}
            />
          </label>
          <button className="wide primary" disabled={busy}>
            إضافة حساب
          </button>
        </form>
        {error && <p role="alert">{error}</p>}
        {list.map((a) => (
          <header key={a.id}>
            <bdi>{a.email}</bdi>
            <button
              disabled={busy}
              onClick={() => {
                if (
                  confirm(
                    "حذف الحساب وإلغاء جلساته؟ لن تُربط طلباته بحساب جديد.",
                  )
                )
                  sync(() => p.api(path + "/" + a.id, "DELETE"));
              }}
            >
              حذف الحساب
            </button>
          </header>
        ))}
      </dialog>
    </>
  );
}
