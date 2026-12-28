import { useRef, useState } from "react";
import { BookOpen, Trash2, X } from "lucide-react";
import type { Portal } from "./hooks/usePortal";
import type { Row } from "./data/mockData";
interface KnowledgeProps {
  readonly employee: Row;
  readonly portal: Portal;
}
type Document = { id: string; title: string; body: string };
export function Knowledge({ employee, portal }: KnowledgeProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [docs, setDocs] = useState<Document[]>([]),
    [error, setError] = useState(""),
    [busy, setBusy] = useState(false),
    [body, setBody] = useState(""),
    [title, setTitle] = useState("");
  const path = "/employees/" + employee.id + "/knowledge";
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError("");
    try {
      await action();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const load = () =>
    run(async () => {
      setDocs(await portal.api<Document[]>(path));
    });
  const add = () =>
    run(async () => {
      const doc = await portal.api<Document>(path, "POST", { title, body });
      setDocs([doc, ...docs]);
      setTitle("");
      setBody("");
    });
  const remove = (id: string) =>
    run(async () => {
      if (!confirm("حذف هذا المصدر من قاعدة المعرفة؟")) return;
      await portal.api(path + "/" + id, "DELETE");
      setDocs(docs.filter((doc) => doc.id !== id));
    });
  return (
    <>
      <button
        onClick={() => {
          dialog.current?.showModal();
          load();
        }}
      >
        <BookOpen />
        قاعدة المعرفة
      </button>
      <dialog ref={dialog} aria-label="قاعدة المعرفة">
        <header>
          <h2>مصادر {employee.name}</h2>
          <button aria-label="إغلاق" onClick={() => dialog.current?.close()}>
            <X />
          </button>
        </header>
        <p>
          أضف معلومات مسموح بمشاركتها مع العملاء فقط. قد تُرسل المقاطع المطابقة
          إلى مزوّد النموذج عند تفعيله. افصل الفقرات بأسطر جديدة.
        </p>
        {!employee.allowed_tools.includes("rag") && (
          <p>
            الاسترجاع متوقف. فعّله من تعديل الموظف لاستخدام المصادر في الردود.
          </p>
        )}
        <form
          className="fields"
          onSubmit={(e) => {
            e.preventDefault();
            add();
          }}
        >
          <label className="wide">
            عنوان المصدر
            <input
              name="title"
              required
              maxLength={120}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
            />
          </label>
          <label className="wide">
            النص أو محتوى الملف
            <textarea
              name="body"
              required
              rows={5}
              maxLength={48000}
              value={body}
              onChange={(e) => setBody(e.target.value)}
            />
            <small>{body.length} / 48000</small>
          </label>
          <label className="wide">
            استيراد ملف حتى 10 ميجابايت
            <small>
              PDF، Word (DOCX)، Excel، PowerPoint (PPTX)، OpenDocument، EPUB،
              الصور، النصوص والبيانات. راجع النص المستخرج قبل الحفظ.
            </small>
            <input
              type="file"
              accept=".pdf,.docx,.xlsx,.xls,.pptx,.odt,.odp,.ods,.epub,.png,.jpg,.jpeg,.webp,.gif,.bmp,.tif,.tiff,.rtf,.html,.htm,.xml,.csv,.tsv,.txt,.md,.markdown,.json,.jsonl,.yaml,.yml,.log,.ini,.toml,.rst,.vtt,.srt,.eml,.tex"
              disabled={busy}
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file)
                  run(async () => {
                    if (file.size > 10 * 1024 * 1024)
                      throw Error("الملف أكبر من 10 ميجابايت");
                    const ext = file.name.split(".").pop()?.toLowerCase() || "";
                    const result = await portal.api<{
                      text: string;
                      truncated: boolean;
                    }>(
                      "/knowledge/preview?extension=" + encodeURIComponent(ext),
                      "POST",
                      file,
                    );
                    setTitle(file.name.slice(0, 120));
                    setBody(result.text);
                    if (result.truncated)
                      setError(
                        "المعاينة تقتصر على أول 48000 حرف. قسّم الملف لإضافة بقية النص.",
                      );
                  });
              }}
            />
          </label>
          {busy && (
            <p role="status" className="wide">
              جارٍ معالجة البيانات…
            </p>
          )}
          {error && (
            <p role="alert" className="wide">
              {error}
            </p>
          )}
          <button
            className="primary wide"
            disabled={
              busy || !title.trim() || !body.trim() || docs.length >= 20
            }
          >
            إضافة مصدر
          </button>
        </form>
        <p>المصادر المحفوظة ({docs.length} من 20)</p>
        {docs.map((d) => (
          <details key={d.id}>
            <summary>{d.title}</summary>
            <p className="whitespace-pre-wrap break-words">{d.body}</p>
            <button disabled={busy} onClick={() => remove(d.id)}>
              <Trash2 />
              حذف المصدر
            </button>
          </details>
        ))}
      </dialog>
    </>
  );
}
