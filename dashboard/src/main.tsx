import { SourcesGuide } from "./Sources";
import { Accounts, Login } from "./Accounts";
import { Guest } from "./Guest";
import { CompanyKey } from "./CompanyKey";
import { createRoot } from "react-dom/client";
import {
  Bot,
  RefreshCw,
  Plus,
  LogOut,
  Search,
  Building2,
  Users,
  UserCheck,
  ScrollText,
  ListChecks,
  MessagesSquare,
} from "lucide-react";
import { nav, pages, admin, names, scope } from "./data/mockData";
import { usePortal, size } from "./hooks/usePortal";
import { Editor } from "./Editor";
import { Record } from "./Record";
import "@fontsource-variable/noto-sans-arabic";
import "./style.css";
interface AppProps {
  readonly title: string;
}
function App({ title }: AppProps) {
  const p = usePortal(),
    s = p.summary,
    k = p.page;
  const brand = (
    <div className="brand">
      <Bot /> فريق
    </div>
  );
  if (!s) return <Login portal={p} />;
  const stats = [
    [Users, "إجمالي الموظفين", s.employees],
    [UserCheck, "موظفون نشطون", s.active_employees],
    ...(admin
      ? ([
          [Building2, "الشركات", s.companies],
          [ScrollText, "عقود نشطة", s.active_contracts],
        ] as const)
      : ([
          [ListChecks, "مهام مفعّلة", s.enabled_tasks],
          [MessagesSquare, "بانتظار تدخّل", s.escalations],
        ] as const)),
  ] as const;
  const visible = p.rows
    .slice(0, size)
    .filter((r) =>
      [
        r.name,
        r.source_name,
        r.company_name,
        r.plan_name,
        r.customer_id,
        r.job_title,
        r.employee_name,
        r.action,
        r.contact,
        ...(r.tasks || []).map((t) => t.title),
      ]
        .join(" ")
        .toLowerCase()
        .includes(p.query.trim().toLowerCase()),
    );
  return (
    <div className="shell">
      <aside>
        {brand}
        <small>{title}</small>
        <nav>
          {nav.map((n) => {
            const [text, Icon] = pages[n];
            return (
              <button
                key={n}
                aria-current={n === k ? "page" : undefined}
                onClick={() => p.go(n)}
              >
                <Icon />
                {text}
              </button>
            );
          })}
          {p.ownerKey && <Accounts portal={p} />}
          {!admin && <Accounts portal={p} customers />}
        </nav>
        <button onClick={() => p.logout(title)}>
          <LogOut /> تسجيل الخروج
        </button>
      </aside>
      <main className="content">
        <header>
          <div>
            <small>مساحة العمل / {title}</small>
            <h1>{s.name || "إدارة المنصّة"}</h1>
          </div>
          <button disabled={p.busy} onClick={() => p.go(k, p.offset)}>
            <RefreshCw /> تحديث
          </button>
        </header>
        {s.status === "suspended" && <p role="alert">حساب الشركة معلّق</p>}
        <div className="stats grid grid-cols-2 lg:grid-cols-4 gap-3">
          {stats.map(([Icon, text, count]) => (
            <section key={text}>
              <Icon />
              <small>{text}</small>
              <b>{count}</b>
            </section>
          ))}
        </div>
        {admin && ["subscriptions", "invoices"].includes(k) && (
          <section>
            <h2>الملخص المالي</h2>
            <p>
              الاشتراكات النشطة {s.active_subscriptions} · الفواتير غير المدفوعة{" "}
              {s.unpaid_invoices}
            </p>
            {s.billing?.map((b) => (
              <p key={b.currency}>
                الإيراد الشهري المتكرر{" "}
                <bdi>
                  {b.mrr.toFixed(2)} {b.currency}
                </bdi>{" "}
                · المبلغ المستحق{" "}
                <bdi>
                  {b.unpaid.toFixed(2)} {b.currency}
                </bdi>
              </p>
            ))}
          </section>
        )}
        {p.secret && (
          <CompanyKey
            company={p.secret}
            dismiss={() => p.setSecret(undefined)}
          />
        )}
        {p.error && !p.edit && <p role="alert">{p.error}</p>}
        {p.notice && <p role="status">{p.notice}</p>}
        {k === "connectors" && <SourcesGuide />}
        <section className="list">
          <header>
            <h2>{pages[k][0]}</h2>
            <label className="search">
              <Search />
              <input
                placeholder="بحث في الصفحة"
                value={p.query}
                onChange={(e) => p.search(e.target.value)}
              />
            </label>
            {names[k] && (admin || k === "employees") && (
              <button className="primary" onClick={() => p.open({ kind: k })}>
                <Plus />
                إضافة {names[k]}
              </button>
            )}
          </header>
          {visible.map((r) => (
            <Record key={r.id} portal={p} item={r} />
          ))}
          {!visible.length && (
            <p className="empty">
              {p.busy
                ? "جارٍ التحميل…"
                : p.error
                  ? "تعذّر عرض البيانات"
                  : p.query
                    ? "لا توجد نتائج مطابقة"
                    : "لا توجد بيانات في هذه الصفحة"}
            </p>
          )}
          <footer>
            <button
              disabled={!p.offset || p.busy}
              onClick={() => p.go(k, p.offset - size)}
            >
              السابق
            </button>
            صفحة {1 + p.offset / size}
            <button
              disabled={p.rows.length <= size || p.busy}
              onClick={() => p.go(k, p.offset + size)}
            >
              التالي
            </button>
          </footer>
        </section>
      </main>
      {p.edit && <Editor portal={p} />}
    </div>
  );
}
createRoot(document.getElementById("root")!).render(
  location.pathname === "/chat" ? (
    <Guest token={location.hash.slice(1)} />
  ) : (
    <App title={scope} />
  ),
);
