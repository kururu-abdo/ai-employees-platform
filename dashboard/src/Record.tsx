import { CheckSource, EmployeeSources, sourceType } from "./Sources";
import { WebChannel, History } from "./WebChannel";
import { Knowledge } from "./Knowledge";
import { Chat } from "./Chat";
import { Pencil, Trash2, Plus, ListChecks } from "lucide-react";
import { admin, Row, labels, names, requestStates } from "./data/mockData";
import { Portal } from "./hooks/usePortal";
interface RecordProps {
  readonly item: Row;
  readonly portal: Portal;
}
export function Record({ item: r, portal: p }: RecordProps) {
  const k = p.page,
    emp = k === "employees",
    editable = !!names[k] && (admin || emp),
    base = "/" + k + "/" + r.id;
  const status = emp
    ? r.active
      ? "active"
      : "inactive"
    : k === "conversations"
      ? r.needs_human
        ? "human"
        : "auto"
      : r.status;
  const title =
    r.name ||
    r.job_title ||
    r.plan_name ||
    r.action ||
    (r.channel_type === "web"
      ? "زائر الويب · " + r.customer_id.slice(-6)
      : r.customer_id) ||
    r.contact ||
    "طلب عميل";
  const info = [
    r.company_name,
    r.channel_type === "web" ? "محادثة ويب" : r.channel_type,
    labels[r.role] || r.role,
    r.channels?.join(" · "),
    r.employee_name,
    r.sector,
    k === "connectors" ? sourceType(r) : r.type,
    r.actor,
    r.note,
    r.due_date,
    r.current_period_end,
    r.end_date,
    k === "companies" && r.contact,
    k === "audit" && new Date(r.created_at * 1000).toLocaleString("ar-EG"),
    r.terms,
  ]
    .filter(Boolean)
    .join("  ·  ");
  const remove = (path: string) => {
    if (
      confirm(
        "تأكيد الحذف؟" +
          (k === "subscriptions" ? " سيحذف الاشتراك وجميع فواتيره." : ""),
      )
    )
      p.mutate(path, "DELETE");
  };
  const tasks = base + "/tasks";
  return (
    <article>
      <div className="line">
        <span className="avatar">{title.slice(0, 1)}</span>
        <div className="identity">
          <strong>{title}</strong>
          <small>{info}</small>
        </div>
        {k === "connectors" && <CheckSource row={r} portal={p} />}
        {r.request_status && (
          <label>
            حالة الطلب
            <select
              value={r.request_status}
              disabled={p.busy}
              onChange={(e) =>
                p.mutate("/leads/" + r.id + "/status", "PATCH", {
                  status: e.target.value,
                })
              }
            >
              {Object.entries(requestStates).map(([value, text]) => (
                <option key={value} value={value}>
                  {text}
                </option>
              ))}
            </select>
          </label>
        )}
        {r.currency && (
          <bdi>
            {r.amount ?? r.monthly_price} {r.currency}
          </bdi>
        )}
        {status && (
          <span className={"badge " + status}>{labels[status] || status}</span>
        )}
        {emp && !admin && <WebChannel portal={p} row={r} />}
        {k === "conversations" && <History portal={p} row={r} />}
        {emp && !admin && <Knowledge employee={r} portal={p} />}
        {emp && !admin && <Chat employee={r} portal={p} />}
        {editable && (
          <>
            <button title="تعديل" onClick={() => p.open({ kind: k, row: r })}>
              <Pencil />
            </button>
            {k !== "companies" && (
              <button title="حذف" onClick={() => remove(base)}>
                <Trash2 />
              </button>
            )}
          </>
        )}
        {admin && k === "subscriptions" && (
          <button onClick={() => p.mutate(base + "/generate-invoice", "POST")}>
            إصدار فاتورة الفترة
          </button>
        )}
        {admin && status === "unpaid" && (
          <button
            onClick={() =>
              confirm("هل تأكدت من استلام المبلغ؟") &&
              p.mutate(base + "/mark-paid", "POST")
            }
          >
            تسجيل السداد
          </button>
        )}
        {status === "human" && (
          <button onClick={() => p.mutate(base + "/resume", "POST")}>
            استئناف الرد
          </button>
        )}
      </div>
      {emp && <EmployeeSources row={r} portal={p} />}
      {emp && (
        <details>
          <summary>
            <ListChecks /> المهام المفعّلة (
            {r.tasks.filter((t) => t.enabled).length} من {r.tasks.length})
          </summary>
          <p>
            تُضاف المهام المفعّلة إلى تعليمات الموظف عند الرد. لا تُنفّذ تلقائيًا في
            موعد محدد.
          </p>
          {r.tasks.map((t) => (
            <div className="line" key={t.id}>
              <div className="identity">
                <strong>{t.title}</strong>
                <small>
                  {[t.trigger_note, t.description].filter(Boolean).join(" · ")}
                </small>
              </div>
              <button
                className={t.enabled ? "badge active" : "badge"}
                onClick={() =>
                  p.mutate(tasks + "/" + t.id, "PATCH", { enabled: !t.enabled })
                }
              >
                {t.enabled ? "تعطيل" : "تفعيل"}
              </button>
              <button
                title="تعديل المهمة"
                onClick={() => p.open({ kind: "tasks", employee: r, row: t })}
              >
                <Pencil />
              </button>
              <button
                title="حذف المهمة"
                onClick={() => remove(tasks + "/" + t.id)}
              >
                <Trash2 />
              </button>
            </div>
          ))}
          <button onClick={() => p.open({ kind: "tasks", employee: r })}>
            <Plus /> إضافة مهمة
          </button>
        </details>
      )}
    </article>
  );
}
