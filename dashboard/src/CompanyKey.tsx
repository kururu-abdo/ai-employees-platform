import { useEffect, useRef, useState } from "react";
import { Copy } from "lucide-react";
interface CompanyKeyProps {
  readonly company: { name: string; key: string };
  readonly dismiss: () => void;
}
export function CompanyKey({ company, dismiss }: CompanyKeyProps) {
  const dialog = useRef<HTMLDialogElement>(null),
    input = useRef<HTMLInputElement>(null);
  const [message, setMessage] = useState("");
  useEffect(() => {
    dialog.current?.showModal();
  }, []);
  async function copy() {
    try {
      await navigator.clipboard.writeText(company.key);
      setMessage("تم نسخ المفتاح");
    } catch {
      input.current?.select();
      setMessage("انسخ المفتاح المحدد يدويًا");
    }
  }
  return (
    <dialog
      ref={dialog}
      onCancel={(e) => e.preventDefault()}
      aria-label="مفتاح الشركة"
    >
      <h2>تم تسجيل {company.name}</h2>
      <p>
        هذا مفتاح الدخول إلى لوحة الشركة. يظهر مرة واحدة فقط. احفظه وشاركه مع
        مسؤول الشركة عبر قناة آمنة.
      </p>
      <input
        ref={input}
        readOnly
        aria-label="مفتاح الشركة"
        dir="ltr"
        value={company.key}
        onFocus={(e) => e.target.select()}
      />
      <p role="status">{message}</p>
      <header>
        <button className="primary" onClick={copy}>
          <Copy />
          نسخ المفتاح
        </button>
        <button onClick={dismiss}>حفظت المفتاح، إغلاق</button>
      </header>
    </dialog>
  );
}
