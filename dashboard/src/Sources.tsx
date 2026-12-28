import { useState } from "react";
import { Row, admin } from "./data/mockData";
import { Portal } from "./hooks/usePortal";

const types: Record<string, string> = {
  csv: "ملف CSV",
  rest: "واجهة REST API",
  sqlite: "قاعدة SQLite",
  postgres: "قاعدة PostgreSQL",
};
export function sourceType(row: Row) {
  const type =
    row.type === "sql"
      ? row.config?.dsn_env
        ? "postgres"
        : "sqlite"
      : row.type;
  return types[type] || type;
}

export function EmployeeSources({ row, portal }: { row: Row; portal: Portal }) {
  const enabled = row.allowed_tools.includes("search_records");
  return (
    <div className="employee-sources">
      <span>
        السجلات ·{" "}
        {row.source_name ? (
          <>
            <bdi>{row.source_name}</bdi> ({types[row.source_type]})
            {!enabled && " · البحث متوقف"}
          </>
        ) : row.connector_id ? (
          "المصدر غير متاح"
        ) : (
          "لا يوجد ربط"
        )}
      </span>
      <span>
        قاعدة المعرفة · عدد المستندات {row.knowledge_count} ·{" "}
        {row.allowed_tools.includes("rag")
          ? "الاسترجاع مفعّل"
          : "الاسترجاع متوقف"}
      </span>
      {!admin && (
        <button onClick={() => portal.go("connectors")}>مصادر البيانات</button>
      )}
    </div>
  );
}

export function CheckSource({ row, portal }: { row: Row; portal: Portal }) {
  const [busy, setBusy] = useState(false),
    [result, setResult] = useState("");
  async function check() {
    setBusy(true);
    setResult("");
    try {
      const status = await portal.api<{ ok: boolean; records: number }>(
        "/connectors/" + row.id + "/health",
      );
      setResult(
        status.ok
          ? "نجحت القراءة · عدد السجلات المسترجعة " + status.records
          : "تعذّرت قراءة المصدر",
      );
    } catch {
      setResult("تعذّر إجراء الفحص");
    } finally {
      setBusy(false);
    }
  }
  const fields = Object.keys(row.mapping?.fields || {});
  return (
    <div>
      {fields.length > 0 && (
        <small>
          الحقول المحددة · <bdi>{fields.join(", ")}</bdi>
        </small>
      )}
      <button disabled={busy} onClick={check}>
        {busy ? "جارٍ الفحص…" : "فحص القراءة"}
      </button>
      <span role="status"> {result}</span>
    </div>
  );
}

export function SourcesGuide() {
  return (
    <section>
      <h2>من أين يحصل الموظف على الإجابات؟</h2>
      <p>
        للبحث في سجلات متغيرة، اطلب من مسؤول المنصة إعداد اتصال للقراءة فقط
        بقاعدة PostgreSQL أو SQLite أو واجهة REST عبر HTTPS أو ملف CSV. حدّد
        البيانات المسموح بعرضها للعملاء والحقول المطلوبة. لا ترسل كلمات المرور
        في المحادثة.
      </p>
      <p>
        افحص القراءة من القائمة، ثم عدّل الموظف واختر المصدر وفعّل «البحث في
        السجلات». نجاح الفحص يؤكد قراءة البيانات فقط. اختبر سؤالًا عن سجل معروف
        من «تجربة الموظف».
      </p>
      <p>
        للملفات والنصوص، افتح «قاعدة المعرفة» بجانب الموظف وفعّل الاسترجاع (RAG).
        الملفات المحفوظة لا تتحدّث تلقائيًا من النظام الخارجي.
      </p>
    </section>
  );
}
