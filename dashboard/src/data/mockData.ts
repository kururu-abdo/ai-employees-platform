import {
  Users,
  Building2,
  ScrollText,
  CreditCard,
  Receipt,
  MessagesSquare,
  History,
  Plug,
  Contact,
} from "lucide-react";
export const admin = location.pathname === "/admin";
export const prefix = admin ? "/admin" : "";
export const scope = admin ? "لوحة المطور" : "لوحة الشركة";
export const pages = {
  employees: ["الموظفون", Users],
  companies: ["الشركات", Building2],
  contracts: ["العقود", ScrollText],
  subscriptions: ["الاشتراكات", CreditCard],
  invoices: ["الفواتير", Receipt],
  conversations: ["المحادثات", MessagesSquare],
  leads: ["طلبات العملاء", Contact],
  connectors: ["مصادر البيانات", Plug],
  audit: ["سجل النشاط", History],
} as const;
export type Page = keyof typeof pages;
export const nav = (Object.keys(pages) as Page[]).filter((p) =>
  admin
    ? !["conversations", "audit", "leads", "connectors"].includes(p)
    : p !== "companies",
);
export const labels: Record<string, string> = {
  active: "نشط",
  suspended: "معلّق",
  paused: "متوقف",
  ended: "منتهٍ",
  draft: "مسودة",
  cancelled: "ملغى",
  past_due: "متأخر",
  paid: "مدفوعة",
  unpaid: "غير مدفوعة",
  customer_service: "خدمة العملاء",
  sales: "المبيعات",
  marketing: "التسويق",
  seo: "تحسين محركات البحث",
  social: "التواصل الاجتماعي",
  inactive: "غير نشط",
  human: "بانتظار تدخّل بشري",
  auto: "رد تلقائي",
};
export const names: Record<string, string> = {
  companies: "شركة",
  employees: "موظف",
  subscriptions: "اشتراك",
  contracts: "عقد",
  tasks: "مهمة",
};
export interface Task {
  id: string;
  title: string;
  description: string;
  trigger_note: string;
  enabled: boolean;
}
export interface Row {
  connector_id?: string;
  source_type: string;
  source_name?: string;
  knowledge_count: number;
  config?: { dsn_env?: string };
  mapping?: { fields?: Record<string, string> };
  id: string;
  name: string;
  company_name: string;
  tenant_id: string;
  role: string;
  active: boolean;
  request_status?: string;
  channel_type: string;
  channels: string[];
  allowed_tools: string[];
  tasks: Task[];
  status: string;
  employee_name: string;
  job_title: string;
  plan_name: string;
  amount: number;
  monthly_price: number;
  currency: string;
  due_date: string;
  sector: string;
  contact: string;
  customer_id: string;
  needs_human: boolean;
  action: string;
  actor: string;
  created_at: number;
  type: string;
  note: string;
  terms: string;
  current_period_end: string;
  end_date: string;
}

export const tools = [
  [
    "search_records",
    "البحث في السجلات",
    "يحتاج إلى مصدر بيانات مرتبط بالموظف.",
  ],
  ["create_lead", "إنشاء طلب عميل", "يتطلب أيضًا إذن الكتابة أدناه."],
  [
    "rag",
    "قاعدة المعرفة (RAG)",
    "استرجاع مقاطع من مصادر الموظف واستخدامها في الرد. أضف المصادر من لوحة الشركة بعد الحفظ.",
  ],
  [
    "voice",
    "التفاعل الصوتي",
    "إملاء الرسائل وقراءة الردود في المتصفحات الداعمة.",
  ],
] as const;

export const requestStates: Record<string, string> = {
  received: "تم الاستلام",
  processing: "قيد المعالجة",
  completed: "مكتمل",
  cancelled: "ملغى",
};
