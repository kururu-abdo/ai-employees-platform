import { useEffect, useState } from "react";
import { Bot, LogOut } from "lucide-react";
import { Chat } from "./Chat";
import { labels, requestStates } from "./data/mockData";
import { endSession } from "./hooks/usePortal";
interface GuestProps {
  readonly token: string;
}
interface Profile {
  name: string;
  company: string;
  voice: boolean;
  login_required: boolean;
  role: string;
  request_label: string | null;
}
type Order = { id: string; note: string; status: string; created_at: number };
function randomID() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) =>
    b.toString(16).padStart(2, "0"),
  ).join("");
}
export function Guest({ token }: GuestProps) {
  const [profile, setProfile] = useState<Profile>(),
    [error, setError] = useState(""),
    [auth, setAuth] = useState(""),
    [login, showLogin] = useState(false),
    [session] = useState(randomID),
    [orders, setOrders] = useState<Order[]>([]),
    [busy, setBusy] = useState(false),
    [notice, setNotice] = useState("");
  const [nonce, setNonce] = useState(randomID);
  async function request<T>(
    path: string,
    data: object = {},
    credential = auth,
  ): Promise<T> {
    const response = await fetch("/public/" + path, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        ...(credential ? { "X-Session": credential } : {}),
      },
      credentials: "omit",
      redirect: "error",
      body: JSON.stringify({ token, ...data }),
    });
    if (response.status === 401 && path !== "login") {
      setAuth("");
      setOrders([]);
      showLogin(true);
      setError("سجّل الدخول للمتابعة.");
    }
    if (!response.ok)
      throw Error(
        (
          {
            401: "تحقق من البريد وكلمة المرور أو سجّل الدخول من جديد.",
            403: "الطلب خارج نطاق عمل الموظف أو غير مسموح به.",
            429: "طلبات كثيرة، حاول بعد دقيقة.",
            404: "رابط المحادثة غير صالح أو متوقف.",
            422: "تحقق من البيانات أو رابط المحادثة.",
          } as Record<number, string>
        )[response.status] || "تعذّر الاتصال بالشركة",
      );
    return response.json();
  }
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    run(async () => setProfile(await request<Profile>("profile")));
  }, [token]);
  async function refresh() {
    setOrders(await request<Order[]>("my-requests"));
  }
  useEffect(() => {
    if (auth) run(refresh);
  }, [auth]);
  return (
    <main className="guest">
      <section>
        <header>
          <div className="brand">
            <Bot />
            {profile?.company || "محادثة العملاء"}
          </div>
          {auth && (
            <button onClick={() => endSession(auth, "حساب العميل")}>
              <LogOut />
              تسجيل الخروج
            </button>
          )}
        </header>
        {error && <p role="alert">{error}</p>}
        {profile ? (
          <>
            <small>{labels[profile.role]} · موظف افتراضي</small>
            {!auth &&
              (login || profile.login_required ? (
                <form
                  className="fields"
                  onSubmit={(e) => {
                    e.preventDefault();
                    const form = Object.fromEntries(
                      new FormData(e.currentTarget),
                    );
                    run(async () => {
                      const reply = await request<{ session: string }>(
                        "login",
                        form,
                      );
                      setAuth(reply.session);
                      showLogin(false);
                    });
                  }}
                >
                  <p className="wide">
                    استخدم حساب العميل الذي أنشأته لك الشركة.
                  </p>
                  <label>
                    البريد الإلكتروني
                    <input
                      type="email"
                      name="email"
                      autoComplete="username"
                      dir="ltr"
                      required
                    />
                  </label>
                  <label>
                    كلمة المرور
                    <input
                      name="password"
                      type="password"
                      autoComplete="current-password"
                      required
                    />
                  </label>
                  <button className="wide primary" disabled={busy}>
                    دخول العميل
                  </button>
                  {!profile.login_required && (
                    <button type="button" onClick={() => showLogin(false)}>
                      متابعة كزائر
                    </button>
                  )}
                </form>
              ) : (
                <button onClick={() => showLogin(true)}>
                  دخول العميل لتقديم الطلبات ومتابعتها
                </button>
              ))}
            {(auth || !profile.login_required) && (
              <Chat
                key={auth ? "user" : "guest"}
                guest={profile}
                sendGuest={(question, contact) =>
                  request("chat", { session, question, contact })
                }
              />
            )}
            {auth && (
              <div className="orders">
                {profile.request_label && (
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      const form = e.currentTarget;
                      const text = new FormData(form).get("text");
                      run(async () => {
                        const reply = await request<{ id: string }>(
                          "requests",
                          { text, nonce },
                        );
                        setNotice("تم تسجيل الطلب رقم " + reply.id);
                        setNonce(randomID());
                        form.reset();
                        await refresh();
                      });
                    }}
                  >
                    <label>
                      {profile.request_label}
                      <textarea
                        name="text"
                        required
                        minLength={3}
                        maxLength={1000}
                        placeholder="اذكر الخدمة المطلوبة وتفاصيلها"
                        onChange={() => setNonce(randomID())}
                      />
                    </label>
                    <button className="primary" disabled={busy}>
                      إرسال الطلب
                    </button>
                  </form>
                )}
                {notice && <p role="status">{notice}</p>}
                <header>
                  <h2>طلباتي مع الموظف</h2>
                  <button disabled={busy} onClick={() => run(refresh)}>
                    تحديث الطلبات
                  </button>
                </header>
                {!orders.length && <small>لا توجد طلبات مسجلة.</small>}
                {orders.map((o) => (
                  <article key={o.id}>
                    <bdi>{o.id}</bdi> ·{" "}
                    <strong>{requestStates[o.status]}</strong>
                    <p>{o.note}</p>
                    <small>
                      {new Date(o.created_at * 1000).toLocaleString("ar-EG")}
                    </small>
                  </article>
                ))}
              </div>
            )}
          </>
        ) : (
          !error && <p>جارٍ الاتصال…</p>
        )}
      </section>
    </main>
  );
}
