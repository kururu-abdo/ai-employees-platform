import { useEffect, useState, useCallback } from "react";
import { admin, prefix, Page, Row, Task } from "../data/mockData";
export type Edit = { kind: Page | "tasks"; row?: Row | Task; employee?: Row };
type Summary = {
  billing?: { currency: string; mrr: number; unpaid: number }[];
  unpaid_invoices?: number;
  active_subscriptions?: number;
  name?: string;
  status?: string;
  employees: number;
  active_employees: number;
  companies: number;
  active_contracts: number;
  enabled_tasks: number;
  escalations: number;
};
export type Api = <T>(
  path: string,
  method?: string,
  data?: unknown,
) => Promise<T>;
export const size = 20;
export function usePortal() {
  const [key, setKey] = useState(""),
    [summary, setSummary] = useState<Summary>(),
    [page, setPage] = useState<Page>("employees"),
    [offset, setOffset] = useState(0),
    [rows, setRows] = useState<Row[]>([]),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(""),
    [revision, refresh] = useState(0),
    [edit, setEdit] = useState<Edit>(),
    [secret, setSecret] = useState<{ key: string; name: string }>(),
    [query, search] = useState(""),
    [notice, setNotice] = useState("");
  const api = useCallback<Api>(
    async (path, method = "GET", data?) => {
      const res = await fetch(path, {
        method,
        redirect: "error",
        cache: "no-store",
        headers: {
          [admin ? "X-Admin-Key" : "X-API-Key"]: key,
          "Content-Type":
            data instanceof File
              ? "application/octet-stream"
              : "application/json",
        },
        body: data instanceof File ? data : JSON.stringify(data),
      });
      if (!res.ok) {
        if (res.status === 401) {
          setBusy(false);
          setError("مفتاح الدخول غير صالح لهذه اللوحة");
          setKey("");
          setSummary(undefined);
          setRows([]);
          setSecret(undefined);
          setEdit(undefined);
          throw Error("مفتاح الدخول غير صالح لهذه اللوحة");
        }
        throw Error(
          (
            {
              409: /accounts|customers/.test(path)
                ? "البريد مستخدم بالفعل"
                : path.endsWith("/knowledge")
                  ? "الحد الأقصى 20 مصدرًا لكل موظف"
                  : "للموظف عقود أو قنوات مرتبطة. يمكنك تعطيله من التعديل.",
              413: "الملف أكبر من الحد المسموح به",
              415: "صيغة الملف غير مدعومة. جرّب تصديره إلى PDF أو نص.",
              422: path.startsWith("/knowledge/preview")
                ? "تعذّر استخراج النص. تحقق من الملف أو قسّمه إلى أجزاء أصغر."
                : "تحقق من الحقول والقيم المدخلة",
              429: "طلبات كثيرة، حاول بعد دقيقة",
              503: "الخدمة غير مهيّأة حاليًا",
            } as Record<number, string>
          )[res.status] || "تعذّر إتمام الطلب",
        );
      }
      return res.json();
    },
    [key],
  );
  useEffect(() => {
    if (!key) return;
    let current = true;
    setBusy(true);
    setRows([]);
    setError("");
    Promise.all([
      api<Summary>(admin ? "/admin/overview" : "/company/overview"),
      api<Row[]>(
        prefix + "/" + page + "?limit=" + (size + 1) + "&offset=" + offset,
      ),
    ])
      .then(([s, r]) => {
        if (current) {
          setSummary(s);
          setRows(r);
        }
      })
      .catch((e) => {
        if (current) setError(e.message);
      })
      .finally(() => {
        if (current) setBusy(false);
      });
    return () => {
      current = false;
    };
  }, [api, page, offset, revision]);
  function go(p: Page, o = 0) {
    setRows([]);
    setPage(p);
    setOffset(o);
    search("");
    setNotice("");
    refresh((v) => v + 1);
  }
  async function mutate(path: string, method: string, data?: unknown) {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await api<{ api_key?: string; name: string }>(
        prefix + path,
        method,
        data,
      );
      setEdit(undefined);
      if (result.api_key) setSecret({ name: result.name, key: result.api_key });
      setNotice("تم حفظ التغييرات");
      if (method === "DELETE" && rows.length === 1 && offset)
        setOffset(offset - size);
      refresh((v) => v + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return {
    ownerKey: !key.startsWith("ss_"),
    logout: (title: string) => endSession(key, title),
    loginPassword: async (data: object) => {
      setBusy(true);
      setError("");
      try {
        const response = await fetch(
          admin ? "/auth/admin/login" : "/auth/company/login",
          {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(data),
            redirect: "error",
          },
        );
        if (!response.ok)
          throw Error(
            response.status === 429
              ? "طلبات كثيرة، حاول بعد دقيقة"
              : "تحقق من البريد وكلمة المرور",
          );
        setKey((await response.json()).session);
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setBusy(false);
      }
    },
    login: (value: string) => {
      setKey(value);
      refresh((v) => v + 1);
    },
    page,
    offset,
    rows,
    busy,
    error,
    summary,
    edit,
    open: (e?: Edit) => {
      setEdit(e);
      setError("");
    },
    secret,
    setSecret,
    query,
    search,
    notice,
    api,
    go,
    mutate,
  };
}
export type Portal = ReturnType<typeof usePortal>;

export async function endSession(session: string, title: string) {
  if (!window.confirm("هل تريد تسجيل الخروج من " + title + "؟")) return;
  if (session.startsWith("ss_")) {
    try {
      const response = await fetch("/auth/logout", {
        method: "POST",
        redirect: "error",
        headers: { "X-Session": session },
      });
      if (!response.ok) throw Error();
    } catch {
      window.alert(
        "تعذّر إنهاء الجلسة على الخادم. سيتم تسجيل الخروج من الجهاز.",
      );
    }
  }
  location.reload();
}
