import { useVoice } from "./hooks/useVoice";
import { useEffect, useRef, useState } from "react";
import { MessageCircle, Send, X } from "lucide-react";
import type { Row } from "./data/mockData";
import type { Portal } from "./hooks/usePortal";

interface EmployeeChatProps {
  readonly employee: Row;
  readonly portal: Portal;
}
type Reply = {
  answer: string;
  reply_model?: string;
  record_source?: string;
  knowledge_titles?: string[];
  lead?: { id: string } | null;
  escalated: boolean;
  connector_unavailable?: boolean;
};
type Turn = Reply & { question: string };

interface GuestChatProps {
  readonly guest: { name: string; voice: boolean };
  readonly sendGuest: (question: string, contact: string) => Promise<Reply>;
}
export function Chat(props: EmployeeChatProps | GuestChatProps) {
  const internal = "employee" in props;
  const employee = internal ? props.employee : props.guest;

  const dialog = useRef<HTMLDialogElement>(null);
  const log = useRef<HTMLDivElement>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [question, setQuestion] = useState("");
  const voice = useVoice((text) =>
    setQuestion((prev) => (prev + " " + text).trim().slice(0, 4000)),
  );
  const enabled = internal
    ? props.employee.allowed_tools.includes("voice")
    : props.guest.voice;
  const [contact, setContact] = useState("");
  const [waiting, setWaiting] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [turns, waiting]);
  async function send() {
    const text = question.trim();
    if (!text || waiting || voice.listening) return;
    setWaiting(true);
    setError("");
    try {
      const reply = internal
        ? await props.portal.api<Reply>(
            "/employees/" + props.employee.id + "/chat",
            "POST",
            { question: text, contact: contact.trim() },
          )
        : await props.sendGuest(text, contact.trim());
      setTurns((previous) => [...previous, { ...reply, question: text }]);
      setQuestion("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setWaiting(false);
    }
  }
  const content = (
    <>
      <header>
        <h2>{employee.name}</h2>
        {internal && (
          <button aria-label="إغلاق" onClick={() => dialog.current?.close()}>
            <X />
          </button>
        )}
      </header>
      <p>
        تتحدث مع موظف افتراضي. تحتفظ الشركة بالرسائل وبيانات التواصل التي
        تُدخلها. لا ترسل كلمات مرور أو معلومات حساسة.
      </p>
      <div ref={log} role="log" className="chat-log">
        {!turns.length && (
          <p>اكتب سؤالك كأنك أحد العملاء. اذكر تفاصيل الطلب في كل رسالة.</p>
        )}
        {turns.map((turn, i) => (
          <div key={i}>
            <div className="question">{turn.question}</div>
            <div className="reply">
              {turn.answer}
              {internal && turn.reply_model && (
                <small>
                  {turn.reply_model === "local-fallback" ? (
                    "رد محلي"
                  ) : (
                    <>
                      النموذج المستخدم <bdi>{turn.reply_model}</bdi>
                    </>
                  )}
                </small>
              )}
              {internal && turn.record_source && (
                <small>مصدر السجلات · {turn.record_source}</small>
              )}
              {internal && !!turn.knowledge_titles?.length && (
                <small>
                  مستندات المعرفة · {turn.knowledge_titles.join("، ")}
                </small>
              )}
              {turn.connector_unavailable && (
                <small>تعذّر الاتصال بمصدر البيانات</small>
              )}
              {internal && turn.lead && (
                <button onClick={() => props.portal.go("leads")}>
                  عرض طلبات العملاء
                </button>
              )}
            </div>
          </div>
        ))}
        {waiting && <p>جارٍ تجهيز الرد…</p>}
      </div>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          send();
        }}
      >
        <label>
          اسم العميل أو رقم التواصل (اختياري)
          <input
            value={contact}
            maxLength={200}
            onChange={(e) => setContact(e.target.value)}
          />
        </label>
        <label>
          رسالتك
          <textarea
            required
            maxLength={4000}
            rows={3}
            value={question}
            disabled={waiting}
            onChange={(e) => setQuestion(e.target.value)}
          />
        </label>
        {enabled && (
          <div className="voice">
            <label>
              لغة الصوت
              <select
                value={voice.language}
                disabled={voice.listening || voice.speaking}
                onChange={(e) => voice.setLanguage(e.target.value)}
              >
                <option value="ar-SA">العربية</option>
                <option value="en-US">English</option>
              </select>
            </label>
            <small>
              قد يعالج مزوّد المتصفح الصوت خارجيًا. راجع النص قبل إرساله.
            </small>
            <div className="line">
              {voice.canListen ? (
                <button type="button" disabled={waiting} onClick={voice.listen}>
                  {voice.listening ? "إنهاء الإملاء" : "إملاء صوتي"}
                </button>
              ) : (
                <small>الإملاء غير متاح في هذا المتصفح.</small>
              )}
              {voice.canSpeak ? (
                <button
                  type="button"
                  disabled={!turns.length || voice.listening}
                  onClick={() =>
                    voice.speaking
                      ? voice.stop()
                      : voice.speak(turns[turns.length - 1].answer)
                  }
                >
                  {voice.speaking ? "إيقاف الصوت" : "قراءة آخر رد"}
                </button>
              ) : (
                <small>قراءة الردود غير متاحة في هذا المتصفح.</small>
              )}
            </div>
            {voice.error && <p role="alert">{voice.error}</p>}
          </div>
        )}
        {error && <p role="alert">{error}</p>}
        <button
          className="primary"
          disabled={waiting || voice.listening || !question.trim()}
        >
          <Send />
          إرسال
        </button>
      </form>
    </>
  );
  if (!internal) return <div className="chat">{content}</div>;
  return (
    <>
      <button
        disabled={!props.employee.active}
        onClick={() => dialog.current?.showModal()}
      >
        <MessageCircle />
        جرّب المحادثة
      </button>
      <dialog
        onClose={voice.stop}
        ref={dialog}
        className="chat"
        aria-label="تجربة المحادثة"
      >
        {content}
      </dialog>
    </>
  );
}
