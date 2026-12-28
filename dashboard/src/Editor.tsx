import { useState, useEffect, useRef } from "react";
import { sourceType } from "./Sources";
import { X } from "lucide-react";
import { admin, labels, names, tools, Row } from "./data/mockData";
import { Api, Portal } from "./hooks/usePortal";
interface EditorProps {
  readonly portal: Portal;
}
function useOptions(api: Api, path: string) {
  const [options, setOptions] = useState<Row[]>([]),
    [failed, fail] = useState(false);
  useEffect(() => {
    let valid = true;
    setOptions([]);
    fail(false);
    async function load() {
      let all: Row[] = [];
      while (valid) {
        const chunk = await api<Row[]>(
          path + "?limit=500&offset=" + all.length,
        );
        all = all.concat(chunk);
        if (chunk.length < 500) break;
      }
      if (valid) setOptions(all);
    }
    if (path)
      load().catch(() => {
        if (valid) fail(true);
      });
    return () => {
      valid = false;
    };
  }, [path, api]);
  return { options, failed };
}
export function Editor({ portal: p }: EditorProps) {
  const { kind, row, employee } = p.edit!;
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  const id = row?.id;
  const values: Record<string, unknown> = { ...row };
  const [tenant, choose] = useState(String(values.tenant_id || ""));
  const needCompany = admin && !id && !["companies", "tasks"].includes(kind);
  const company = useOptions(p.api, needCompany ? "/admin/companies" : "");
  const source = admin ? "/admin/companies/" + tenant : "";
  const options = useOptions(
    p.api,
    (!admin || tenant) && ["employees", "contracts"].includes(kind)
      ? source + (kind === "employees" ? "/connectors" : "/employees")
      : "",
  );
  const input = (
    k: string,
    title: string,
    d = "",
    type = "text",
    required = false,
  ) => (
    <label>
      {title}
      <input
        name={k}
        type={type}
        list={k === "model" ? "employee-models" : undefined}
        required={required}
        defaultValue={String(values[k] ?? d)}
        min={type === "number" ? 0 : undefined}
        step={type === "number" ? "0.01" : undefined}
        maxLength={k === "currency" ? 3 : 200}
      />
    </label>
  );
  const area = (k: string, title: string) => (
    <label className="wide">
      {title}
      <textarea name={k} defaultValue={String(values[k] ?? "")} />
    </label>
  );
  const check = (k: string, title: string, d = true) => (
    <label>
      <input
        type="checkbox"
        name={k}
        defaultChecked={Boolean(values[k] ?? d)}
      />{" "}
      {title}
    </label>
  );
  const select = (k: string, title: string, items: string[]) => (
    <label>
      {title}
      <select name={k} defaultValue={String(values[k] ?? items[0])}>
        {items.map((x) => (
          <option key={x} value={x}>
            {labels[x]}
          </option>
        ))}
      </select>
    </label>
  );
  const link = kind === "employees" ? "connector_id" : "employee_id";
  const linked = ["employees", "contracts"].includes(kind);
  const unavailable =
    linked &&
    !!values[link] &&
    !options.options.some((o) => o.id === values[link]);
  function submit(form: HTMLFormElement) {
    const data: Record<string, unknown> = Object.fromEntries(
      new FormData(form),
    );
    for (const k of ["enabled", "active", "allow_writes"])
      if (form.elements.namedItem(k)) data[k] = k in data;
    if (kind === "employees")
      data.allowed_tools = new FormData(form).getAll("allowed_tools");
    for (const k of ["channels"])
      if (k in data)
        data[k] = String(data[k])
          .split(/[,،]/)
          .map((x) => x.trim())
          .filter(Boolean);
    if (linked && !data[link]) data[link] = null;
    if (kind === "subscriptions" && !id) {
      if (!data.current_period_start) delete data.current_period_start;
      if (!data.current_period_end) delete data.current_period_end;
    }
    if ("monthly_price" in data)
      data.monthly_price = Number(data.monthly_price);
    let path =
      kind === "tasks" ? "/employees/" + employee!.id + "/tasks" : "/" + kind;
    if (kind === "employees" && needCompany) {
      path = "/companies/" + tenant + "/employees";
      delete data.tenant_id;
    }
    p.mutate(path + (id ? "/" + id : ""), id ? "PATCH" : "POST", data);
  }
  return (
    <dialog ref={dialog} onCancel={() => p.open()}>
      <header>
        <h2>
          {id ? "تعديل" : "إضافة"} {names[kind]}{" "}
          {employee && " · " + employee.name}
        </h2>
        <button onClick={() => p.open()} aria-label="إغلاق">
          <X />
        </button>
      </header>
      <form
        className="fields"
        onSubmit={(e) => {
          e.preventDefault();
          submit(e.currentTarget);
        }}
      >
        {needCompany && (
          <label className="wide">
            الشركة
            <select
              name="tenant_id"
              required
              value={tenant}
              onChange={(e) => choose(e.target.value)}
            >
              <option value="">اختر الشركة</option>
              {company.options.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </select>
          </label>
        )}
        {["companies", "employees"].includes(kind) &&
          input("name", "الاسم", "", "text", true)}
        {kind === "companies" && (
          <>
            {!id && (
              <p className="wide">
                عند التسجيل سيُنشأ مفتاح دخول فريد لهذه الشركة ويُعرض مرة واحدة.
              </p>
            )}
            {input("sector", "القطاع")}
            {input("contact", "بيانات التواصل")}
            {select("status", "الحالة", ["active", "suspended"])}
          </>
        )}
        {kind === "employees" && (
          <>
            {select("role", "الوظيفة", [
              "customer_service",
              "sales",
              "marketing",
              "seo",
              "social",
            ])}
            {input("model", "النموذج", "local-fallback")}
            <datalist id="employee-models">
              <option value="local-fallback">رد محلي</option>
              <option value="gemini-3.1-flash-lite">Gemini Flash Lite</option>
            </datalist>
            {input("channels", "القنوات بفواصل", "web")}
            <fieldset className="wide capabilities">
              <legend>الأدوات والقدرات</legend>
              {tools.map(([key, label, hint]) => (
                <label key={key}>
                  <input
                    type="checkbox"
                    name="allowed_tools"
                    value={key}
                    defaultChecked={(
                      (values.allowed_tools as string[] | undefined) ?? [
                        "search_records",
                      ]
                    ).includes(key)}
                  />{" "}
                  {label}
                  <small>{hint}</small>
                </label>
              ))}
            </fieldset>
            {area("instructions", "تعليمات الموظف")}
            {check("active", "تفعيل الموظف")}
            {check("allow_writes", "السماح بتسجيل طلبات العملاء", false)}
          </>
        )}
        {linked && (
          <label key={tenant + options.options.length}>
            {kind === "employees" ? "مصدر البيانات" : "الموظف"}
            <select name={link} defaultValue={String(values[link] ?? "")}>
              <option value="">بدون ربط</option>
              {options.options.map((o) => (
                <option value={o.id} key={o.id}>
                  {o.name}
                  {kind === "employees" && " · " + sourceType(o)}
                </option>
              ))}
            </select>
            {kind === "employees" && (
              <small>
                اختر مصدرًا مسجّلًا للشركة وفعّل البحث في السجلات. لإضافة اتصال جديد
                تواصل مع مسؤول المنصة. قاعدة المعرفة تعمل بشكل مستقل.
              </small>
            )}
          </label>
        )}
        {kind === "tasks" && (
          <>
            {input("title", "المهمة", "", "text", true)}
            {input("trigger_note", "متى تنطبق؟")}
            {area("description", "التعليمات")}
            {check("enabled", "مفعّلة")}
          </>
        )}
        {kind === "contracts" && (
          <>
            {input("job_title", "المسمى الوظيفي", "", "text", true)}
            {input("role", "الدور")}
            {input("start_date", "تاريخ البداية", "", "date")}
            {input("end_date", "تاريخ النهاية", "", "date")}
            {select("status", "الحالة", ["draft", "active", "paused", "ended"])}
            {area("terms", "شروط العقد")}
          </>
        )}
        {kind === "subscriptions" && (
          <>
            {input("plan_name", "الخطة", "", "text", true)}
            {select("status", "الحالة", ["active", "past_due", "cancelled"])}
            {input("current_period_start", "بداية الفترة", "", "date")}
            {input("current_period_end", "نهاية الفترة", "", "date")}
            {id && input("next_billing_date", "الفاتورة التالية", "", "date")}
          </>
        )}
        {["subscriptions", "contracts"].includes(kind) && (
          <>
            {input("monthly_price", "السعر الشهري", "0", "number", true)}
            {input("currency", "العملة", "SAR", "text", true)}
          </>
        )}
        {(options.failed || company.failed || unavailable) && (
          <p className="wide">تحقق من توفر البيانات المرتبطة قبل الحفظ</p>
        )}
        {p.error && (
          <p role="alert" className="wide">
            {p.error}
          </p>
        )}
        <button
          className="primary wide"
          disabled={p.busy || options.failed || company.failed || unavailable}
        >
          حفظ التغييرات
        </button>
      </form>
    </dialog>
  );
}
