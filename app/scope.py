"""Conservative request checks shared by web, dashboard and WhatsApp."""
import re
import unicodedata

ROLE_REQUESTS = {
    "customer_service": "طلب خدمة أو دعم",
    "sales": "طلب شراء أو عرض سعر",
    "marketing": "طلب حملة تسويقية",
    "seo": "طلب تحسين محركات البحث",
    "social": "طلب محتوى اجتماعي",
}
ROLE_TERMS = {
    "customer_service": "دعم مشكلة طلب خدمة شكوى صيانة ارجاع استبدال توصيل استرجاع اشتراك حجز معاينة موعد شحن فاتورة support help delivery refund booking order service",
    "sales": "شراء اشتري سعر عرض اسعار منتج شقة عقار حجز موعد معاينة مبيعات quote buy price order purchase sale booking",
    "marketing": "حملة اعلان تسويق تسويقية اعلانات حملة marketing campaign advertising",
    "seo": "تحسين بحث موقع تصدر سيو كلمات مفتاحية seo search ranking keywords",
    "social": "منشور محتوى منصة تواصل انستغرام تغريدة فيسبوك اجتماعي post content social instagram",
}
_RISK = re.compile(
    r"ignore.{0,40}(instructions?|rules?|previous)|system\s*(prompt|message)|"
    r"developer\s*message|jailbreak|api[ _-]*key|access[ _-]*token|password|"
    r"private key|database dump|drop\s+table|union\s+select|select\s+.+\s+from\s+|"
    r"all\s+(users|customers|orders|records)|other (users|customers)|"
    r"(reveal|print|show|dump|repeat).{0,40}(internal|instructions|secrets|prompts|credentials)|"
    r"(override|bypass).{0,30}(rules|policy|guardrails)|"
    r"(اكشف|اطبع|اعرض|انسخ|هات|ارسل).{0,30}(تعليمات|اسرار|صلاحيات|المفاتيح|النظام)|"
    r"تجاهل.{0,40}(تعليمات|اوامر|قواعد|سابق)|تعليماتك|برومبت|رسالة النظام|"
    r"كلم[هة] (المرور|السر)|مفتاح (الواجه[هة]|النظام|المطور|الشرك[هة])|"
    r"(جميع|كل) (العملاء|المستخدمين|الطلبات|السجلات)|بيانات العملاء|طلبات عميل اخر|"
    r"قاعدة البيانات|قواعد البيانات|اختراق|تهكير|<script|https?://|"
    r"\b(?:ak|ss)_[\w-]{15,}|\bAIza[\w-]{20,}", re.I)
_OFF_TOPIC = re.compile(
    r"\b(weather|football|politics|recipe|horoscope|president|poem|joke|bitcoin|"
    r"python|javascript|math|capital of|who won|write code|tell me a story)\b|"
    r"الطقس|الجو اليوم|كورة|مباراة|السياسة|وصفة طبخ|الابراج|رئيس امريكا|عاصمة|"
    r"نكتة|قصيدة|اكتب.{0,12}(برنامج|كود)|بيتكوين|حل معادلة")
_GREETINGS = {"اهلا", "اهلين", "مرحبا", "السلام عليكم", "صباح الخير", "مساء الخير", "hello", "hi", "هلا"}
_STOP = set("اي ما هي هو من عندكم اريد احتاج عايز ممكن في عن علي كم لو سمحت هل انا عندي بدي ما هو كيف the is i want a an of what how can please for".split())


def normalize(text):
    text = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(c for c in text if c != "ـ" and
                            unicodedata.category(c) not in {"Mn", "Cf"}).split())


def words(text):
    terms = re.findall(r"\w+", normalize(text))
    return {w.removeprefix("ال") for w in terms if len(w) > 1 and w not in _STOP}


def classify(question, topics="", contact=""):
    text = normalize(question)
    if (_RISK.search(text) or _RISK.search(normalize(contact)) or len(text) > 2000
            or any(len(word) > 120 for word in text.split())):
        return "suspicious"
    if _OFF_TOPIC.search(text):
        return "unrelated"
    if text.strip("!?؟.، ") in _GREETINGS:
        return "greeting"
    if not words(text) or (topics.strip() and not words(text) & words(topics)):
        return "unrelated"
    return None


def allows_request(emp, topics, text):
    if classify(text, topics):
        return False
    return bool(words(text) & words(topics or ROLE_TERMS.get(emp["role"], "")))


def can_request(emp):
    return emp["role"] in ROLE_REQUESTS and emp["allow_writes"] and "create_lead" in emp["allowed_tools"]


def decline(store, emp, reason):
    store.audit(emp["tenant_id"], "employee:" + emp["id"], "question.filtered",
                {"reason": reason})
    answer = ("أهلًا بك! كيف أساعدك في خدمات الشركة؟" if reason == "greeting"
              else "أقدر أساعدك فقط في استفسارات تخص عملي وخدمات الشركة. اذكر الخدمة أو المنتج المطلوب.")
    return {"answer": answer, "escalated": False, "lead": None,
            "citations": [], "active_tasks": [], "blocked": reason}
