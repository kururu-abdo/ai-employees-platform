import { useRef, useState } from "react";
import { Link2, X, MessagesSquare } from "lucide-react";
import type { Portal } from "./hooks/usePortal";
import type { Row } from "./data/mockData";
interface WebChannelProps {
  readonly row: Row;
  readonly portal: Portal;
}
export function WebChannel({ row, portal }: WebChannelProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [url, setUrl] = useState<string>(),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [copied, setCopied] = useState(false);
  const [policy, setPolicy] = useState<{
      login_required: boolean;
      topics: string;
    }>(),
    [saved, setSaved] = useState(false);
  const policyPath = "/employees/" + row.id + "/policy";
  async function savePolicy() {
    setBusy(true);
    setError("");
    setSaved(false);
    try {
      await portal.api(policyPath, "PATCH", policy);
      setSaved(true);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function sync(method: string) {
    if (
      method !== "GET" &&
      url &&
      !confirm("سيتوقف الرابط الحالي فورًا. هل تريد المتابعة؟")
    )
      return;
    setBusy(true);
    setError("");
    setCopied(false);
    try {
      if (method === "GET") {
        setPolicy(undefined);
        setSaved(false);
        setPolicy(
          await portal.api<{ login_required: boolean; topics: string }>(
            policyPath,
          ),
        );
      }
      const link = await portal.api<{ token: string | null; origin?: string }>(
        "/employees/" + row.id + "/web-link",
        method,
      );
      setUrl(
        link.token
          ? (link.origin || location.origin) + "/chat#" + link.token
          : "",
      );
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const active = row.active && row.channels.includes("web");
  return (
    <>
      <button
        onClick={() => {
          setUrl(undefined);
          dialog.current?.showModal();
          sync("GET");
        }}
      >
        <Link2 />
        رابط العملاء
      </button>
      <dialog ref={dialog} aria-label="رابط العملاء">
        <header>
          <h2>محادثة {row.name}</h2>
          <button aria-label="إغلاق" onClick={() => dialog.current?.close()}>
            <X />
          </button>
        </header>
        <p>
          راجع المصادر قبل نشر الرابط. الاستفسارات متاحة حسب إعداد الدخول،
          وتقديم الطلبات يتطلب حساب عميل وإذن إنشاء الطلبات والكتابة.
        </p>
        {policy && (
          <div className="policy">
            <label>
              <input
                type="checkbox"
                checked={policy.login_required}
                onChange={(e) => {
                  setSaved(false);
                  setPolicy({ ...policy, login_required: e.target.checked });
                }}
              />{" "}
              إلزام العميل بتسجيل الدخول قبل المحادثة
            </label>
            <label>
              موضوعات عمل الموظف
              <textarea
                maxLength={600}
                value={policy.topics}
                placeholder="مثال: شقة، فيلا، إيجار، حجز، معاينة"
                onChange={(e) => {
                  setSaved(false);
                  setPolicy({ ...policy, topics: e.target.value });
                }}
              />
            </label>
            <small>
              عند تحديد الموضوعات يجب أن تتضمن الرسالة كلمة مطابقة. ينطبق ذلك
              أيضًا على واتساب وتجربة الموظف. اتركه فارغًا للاعتماد على المصادر
              والدور.
            </small>
            <button disabled={busy} onClick={savePolicy}>
              حفظ ضوابط القناة
            </button>
            {saved && <small role="status">تم حفظ ضوابط القناة</small>}
          </div>
        )}
        {!active && <p>فعّل الموظف وأضف web إلى قنواته من شاشة التعديل.</p>}
        {["localhost", "127.0.0.1", "[::1]"].includes(
          url ? new URL(url).hostname : location.hostname,
        ) && (
          <p>
            هذا الرابط يعمل على جهازك فقط. لمشاركة الرابط خارج الجهاز، شغّل
            المنصة على نطاق متاح للعملاء عبر HTTPS.
          </p>
        )}
        {url && (
          <>
            <input
              aria-label="رابط المحادثة"
              dir="ltr"
              readOnly
              value={url}
              onFocus={(e) => e.target.select()}
            />
            <header>
              <button
                disabled={busy}
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(url);
                    setCopied(true);
                  } catch {
                    setError("انسخ الرابط يدويًا من الحقل");
                  }
                }}
              >
                {copied ? "تم النسخ" : "نسخ الرابط"}
              </button>
              <a href={url} target="_blank" rel="noreferrer">
                فتح المحادثة
              </a>
            </header>
          </>
        )}
        {busy && <p role="status">جارٍ تحديث الرابط…</p>}
        {error && <p role="alert">{error}</p>}
        {url !== undefined && (
          <header>
            <button
              className="primary"
              disabled={!active || busy}
              onClick={() => sync("POST")}
            >
              {url ? "تغيير الرابط" : "تفعيل رابط العملاء"}
            </button>
            {url && (
              <button disabled={busy} onClick={() => sync("DELETE")}>
                إيقاف الرابط
              </button>
            )}
          </header>
        )}
      </dialog>
    </>
  );
}
interface HistoryProps extends WebChannelProps {}
export function History({ row, portal }: HistoryProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [messages, setMessages] = useState<
      { direction: string; body: string; created_at: number }[]
    >([]),
    [notice, setNotice] = useState("");
  async function show() {
    dialog.current?.showModal();
    setMessages([]);
    setNotice("جارٍ تحميل الرسائل…");
    try {
      const data = await portal.api<typeof messages>(
        "/conversations/" + row.id + "/messages",
      );
      setMessages(data);
      setNotice(data.length ? "" : "لا توجد رسائل");
    } catch (e) {
      setNotice((e as Error).message);
    }
  }
  return (
    <>
      <button onClick={show}>
        <MessagesSquare />
        عرض الرسائل
      </button>
      <dialog ref={dialog}>
        <header>
          <h2>آخر 100 رسالة</h2>
          <button aria-label="إغلاق" onClick={() => dialog.current?.close()}>
            <X />
          </button>
        </header>
        {notice && <p>{notice}</p>}
        {messages.map((m, i) => (
          <article key={i}>
            <strong>{m.direction === "in" ? "العميل" : "الموظف"}</strong>
            <small>
              {new Date(m.created_at * 1000).toLocaleString("ar-EG")}
            </small>
            <p className="whitespace-pre-wrap break-words">{m.body}</p>
          </article>
        ))}
      </dialog>
    </>
  );
}
