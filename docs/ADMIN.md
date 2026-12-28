# Developer admin dashboard, contracts & subscriptions

The owner/developer panel lives at **`/admin`** — an Arabic RTL dashboard
served by FastAPI from `app/static`. The React + TypeScript source is in
`dashboard/`. Rebuild using `cd dashboard && npm ci && npm run build`.
The company portal at `/dashboard` uses `X-API-Key` for its own overview,
employees, duties, contracts, subscriptions, invoices, leads, conversation
handoffs, data sources and audit log. The search field filters the current page.

## Access

See [دليل القنوات والحسابات](CHANNELS.md) for separate email login, customer account creation, channel policy and order tracking.

Set the developer key in the server environment and log in with it:

```bash
ADMIN_API_KEY=<long-random-secret> .venv/bin/uvicorn app.main:app --port 8000
# open http://localhost:8000/admin
```

- The key is sent as `X-Admin-Key`, compared hashed (`hmac.compare_digest`
  over SHA-256), and kept in memory until logout or page reload.
- Without `ADMIN_API_KEY` set, `/admin/*` APIs return `503`.
- Tenant (company) API keys (`X-API-Key`) never satisfy developer scope —
  proven by test. Companies see only their own contracts, subscriptions and
  invoices via `GET /contracts`, `GET /subscriptions`, `GET /invoices`.

## What the dashboard manages

| Tab | Purpose |
|---|---|
| الملخص المالي | Subscription and invoice tabs show monthly revenue and unpaid amounts by currency |
| الشركات | Create company (API key shown once), sector/contact, suspend/activate |
| الموظفون ومهامهم | Define an employee: company, name, job/role, instructions, model, channels, tools, write permission, data connector — and a **tasks editor** (title, description, trigger/schedule note, enabled toggle per duty) |
| العقود | Contract per company + employee (or company-wide): job title, role, start/end, monthly price, currency, status (`draft/active/paused/ended`), terms |
| الاشتراكات والفواتير | Monthly plan per company, invoice generation for the current period, mark paid |

## Employee tasks

Tasks are first-class rows (`employee_tasks`), editable per employee via
the dashboard or API (`GET/POST/PATCH/DELETE /employees/{id}/tasks`,
admin equivalents under `/admin/employees/{id}/tasks`). Creating or
patching an employee accepts a `tasks` list (patch = replace-all, while the UI edits individual tasks). **Enabled tasks are injected into the employee's
runtime instructions** on every message (`build_instructions`), so editing
duties changes behavior immediately; disabled tasks are excluded — both
proven by test. The chat response also returns `active_tasks`.

## Contracts

A contract records the commercial agreement for one employee's job at one
company (or the company generally when `employee_id` is empty): job title,
role, dates, monthly price, status and terms. CRUD is developer-scoped
(`/admin/contracts`); companies can read their contracts and create drafts via
`/contracts`. Every create/update/delete is audit-logged.

## Subscriptions & invoices (record-keeping only)

- A subscription is a company's monthly plan: plan name, monthly price,
  currency, `billing_cycle=monthly`, status
  (`active/past_due/cancelled`), current period and next billing date.
- Creating an **active** subscription generates the current period's
  invoice automatically; `POST /admin/subscriptions/{id}/generate-invoice`
  is idempotent per period. Invoices carry period, amount, issued/due
  dates and `unpaid/paid` status; `POST /admin/invoices/{id}/mark-paid`
  records payment and clears a `past_due` subscription back to `active`.
- **There is no payment gateway.** No card is charged, no money moves;
  this is bookkeeping so the developer can track who owes what. Collect
  payment however you already do (transfer, payment link, …) and mark the
  invoice paid. Wiring a gateway (Moyasar, Stripe, Tap, …) is a future
  adapter on top of these records.
- MRR on the overview = sum of monthly prices of `active` subscriptions.

## Enforcement

- **Suspended company** (`status=suspended`) or **no active subscription**
  (when the company has subscriptions on file but none active) blocks
  employee replies on every channel: the customer gets a polite
  suspension/escalation message, no records are searched, no lead is
  written, and a `reply.blocked` audit entry records the reason.
- Companies with **no subscription on file** (demo/legacy) keep replying,
  so existing tenants don't break when this feature lands.
- Company status, contract, subscription and invoice changes are all
  audit-logged with actor `developer`.

## Customer onboarding and employee capabilities

Create a company under **الشركات → إضافة شركة** in `/admin`. The registration
response returns a fresh tenant key once. Copy it before dismissing the dialog
and deliver it privately to the company's administrator. The server stores its
hash. Never share the developer key. Both dashboards ask for confirmation on
explicit logout. An invalid key still ends access immediately.

In `/dashboard`, choose **الموظفون → تعديل → الأدوات والقدرات**.
Each employee has an independent tool allowlist.

- **البحث في السجلات** uses the linked connector.
- **إنشاء طلب عميل** also requires write permission.
- **قاعدة المعرفة (RAG)** retrieves up to three keyword-matched excerpts
  from that employee's sources. Add or remove them under **قاعدة المعرفة**.
  Paste text or import a file for review. Each employee can have 20
  documents, each up to 48,000 characters. Put separate topics on separate
  lines. Local mode returns cited excerpts. A configured model can generate a
  reply from the retrieved material. Only add customer-facing information.
  Disabling retrieval preserves the documents. Deleting a document does not
  erase excerpts already recorded in message history.
- **التفاعل الصوتي** enables opt-in Arabic or English dictation and playback
  in **جرّب المحادثة**. Review the transcript before sending. Browser support,
  microphone access and available voices vary. Speech services may process
  audio outside the platform. Text input remains available.

The tenant API accepts `rag` and `voice` in `allowed_tools`. Use GET or POST on
`/employees/{eid}/knowledge` with `title` and `body` on create, and DELETE
on `/employees/{eid}/knowledge/{doc_id}`. All require the company's key.

## ملفات المعرفة

من لوحة الشركة افتح **الموظفون ← قاعدة المعرفة**. استورد ملفًا واحدًا في كل مرة، وراجع العنوان والنص المستخرج ثم اضغط **إضافة مصدر**. فعّل **قاعدة المعرفة (RAG)** من تعديل الموظف لاستخدامها. يتم حفظ النص الذي اعتمدته فقط. قد تحتوي الملفات على بيانات داخلية، فاحذف أي معلومات لا يجوز للموظف مشاركتها مع العملاء.

- المستندات والجداول والعروض تشمل PDF وDOCX وXLSX وXLS وPPTX وODT وODS وODP وRTF وEPUB.
- الصور تشمل PNG وJPG وJPEG وWebP وGIF وBMP وTIF وTIFF. يُقرأ الإطار الأول من الصور المتعددة. يحتاج استخراج نص الصور وصفحات PDF الخالية من طبقة نص إلى Tesseract مع حزمتَي العربية والإنجليزية. يتضمنهما Dockerfile. راجع نتائج القراءة الآلية.
- النصوص تشمل TXT وMD وMarkdown وCSV وTSV وJSON وJSONL وXML وHTML وHTM وYAML وYML وLOG وINI وTOML وRST وTEX وEML وSRT وVTT. يمكن استيراد نص الترجمة المصاحب لتسجيل صوتي أو فيديو. لا تُفرّغ التسجيلات نفسها تلقائيًا.
- الحد الأقصى للملف 10 ميجابايت و150 صفحة لملف PDF. تُعرض أول 48000 محرف مع تنبيه عند تجاوزها. قسّم الملفات الطويلة أو التي تستغرق معالجتها أكثر من 45 ثانية. حوّل الملفات المشفرة أو الصيغ القديمة غير المدعومة إلى PDF قابل للقراءة أولًا.

## رابط محادثة العملاء

1. فعّل الموظف وأضف قناة `web` في إعداداته. راجع مصادر البيانات وإذن إنشاء طلبات العملاء. التفاعل الصوتي اختياري في المتصفحات الداعمة.
2. افتح **رابط العملاء ← تفعيل رابط العملاء**. يمكن لحامل الرابط الاستفسار عند السماح بالزوار. إذا اخترت إلزام تسجيل الدخول، يحتاج إلى حساب عميل في الشركة. جرّب الرابط في نافذة خاصة قبل مشاركته. روابط 127.0.0.1 متاحة على الجهاز المحلي فقط.
3. افتح **المحادثات ← عرض الرسائل** لمراجعة آخر 100 رسالة لكل محادثة. إذا لم يجد الموظف إجابة، تُعلّم المحادثة للمراجعة البشرية وتتوقف الردود التلقائية لهذه الجلسة حتى استئنافها. يمكن استخدام معلومات التواصل الاختيارية للمتابعة. الزائر يبدأ محادثة جديدة بعد التحديث. العميل المسجل يرتبط بحسابه والرابط الحالي.
4. استخدم **تغيير الرابط** لإبطال الرابط السابق أو **إيقاف الرابط** لمنع الوصول. لا تشارك مفتاح الشركة. لا تُدرج روابط العملاء في السجلات العامة.
