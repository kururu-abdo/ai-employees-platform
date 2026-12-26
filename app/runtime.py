"""Employee runtime: grounded answering over connector data.

Deterministic local fallback answers from records only, cites record IDs, and
refuses/escalates when there is no evidence. If LLM_API_KEY is set, an
OpenAI-compatible model rewrites the grounded answer (employee.model picks
the model); any LLM failure falls back to the deterministic answer.
"""
import json
import os
import re
import urllib.request

from .connectors import ConnectorError, build_connector

STOP = set("the a an in of for to and or is are i want need show me please "
           "في من إلى على عن ما هي هو أنا عايز أريد ابحث عن عندكم فيه".split())
BOOKING = ("book", "booking", "reserve", "احجز", "حجز", "موعد", "معاينة")


def _is_arabic(text):
    return bool(re.search(r"[؀-ۿ]", text))


def _terms(question):
    words = re.findall(r"[\w؀-ۿ]+", question.lower())
    return [w for w in words if w not in STOP and not w.isdigit()]


def _filters(question):
    f = {}
    nums = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", question)]
    if nums and any(w in question.lower() for w in
                    ("under", "below", "max", "أقل", "تحت", "بحدود", "budget")):
        f["price_max"] = max(nums)
    m = re.search(r"(\d+)\s*(?:rooms?|bedrooms?|غرف|غرفة)", question.lower())
    if m:
        f["rooms_min"] = int(m.group(1))
    return f


def _format_record(r, arabic):
    bits = [str(r.get("title") or r.get("id"))]
    if r.get("city"):
        bits.append(str(r["city"]))
    if r.get("rooms") is not None:
        bits.append(f"{r['rooms']} {'غرف' if arabic else 'rooms'}")
    if r.get("price") is not None:
        bits.append(f"{r['price']} {'ريال' if arabic else 'SAR'}")
    return " — ".join(bits) + f" [{r.get('id')}]"


def build_instructions(employee, tasks):
    """Employee instructions + enabled duties, as runtime context."""
    text = employee.get("instructions", "")
    enabled = [t for t in tasks if t.get("enabled", True)]
    if enabled:
        lines = ["مهامك ومسؤولياتك (Your duties):"]
        for t in enabled:
            line = f"- {t['title']}"
            if t.get("description"):
                line += f": {t['description']}"
            if t.get("trigger_note"):
                line += f" ({t['trigger_note']})"
            lines.append(line)
        text = (text + "\n" + "\n".join(lines)).strip()
    return text


def _llm_rewrite(employee, question, grounded, instructions=None):
    key = os.environ.get("LLM_API_KEY")
    if not key or employee["model"] == "local-fallback":
        return None
    base = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")
    body = json.dumps({
        "model": employee["model"],
        "messages": [
            {"role": "system", "content": (instructions or employee["instructions"]) +
             "\nAnswer ONLY from the records below. Keep citations like [id]. "
             "If records don't answer, say so and offer human escalation."},
            {"role": "user", "content": f"Question: {question}\nRecords:\n{grounded}"},
        ], "temperature": 0.2}).encode()
    if not base.startswith("https://") and os.environ.get("LLM_ALLOW_HTTP") != "1":
        return None
    req = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=body,
                                 headers={"Content-Type": "application/json",
                                          "Authorization": f"Bearer {key}"})
    try:
        timeout = max(1, min(float(os.environ.get("LLM_TIMEOUT", "15")), 60))
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read(1024 * 1024).decode())
        return data["choices"][0]["message"]["content"]
    except Exception:
        return None  # deterministic fallback always available


def chat(store, tenant_id, employee, question, contact="", idempotency_key=None):
    """Returns dict(answer, citations, escalated, lead). Raises PermissionError
    only via result flag for denied writes — chat itself never crashes on it."""
    arabic = _is_arabic(question)
    tasks = store.list_tasks(tenant_id, employee["id"], enabled_only=True)
    active_tasks = [t["title"] for t in tasks]
    instructions = build_instructions(employee, tasks)
    blocked = store.company_block_reason(tenant_id)
    if blocked:
        store.audit(tenant_id, f"employee:{employee['id']}", "reply.blocked",
                    {"reason": blocked})
        return {"answer": ("عذراً، الخدمة موقوفة مؤقتاً لهذه الجهة. "
                           "حأصعّد طلبك لفريقنا يتواصل معاك.") if arabic else
                ("Sorry, this service is temporarily suspended for this "
                 "company; escalating to our team."),
                "citations": [], "escalated": True, "lead": None,
                "active_tasks": active_tasks, "blocked": blocked}
    if not employee["active"]:
        return {"answer": "هذا الموظف موقوف حالياً." if arabic else
                "This employee is currently inactive.",
                "citations": [], "escalated": True, "lead": None,
                "active_tasks": active_tasks}

    connector_row = store.get_connector(tenant_id, employee.get("connector_id"))
    records = []
    connector_down = False
    if connector_row and "search_records" in employee["allowed_tools"]:
        try:
            records = build_connector(connector_row).search(
                _terms(question), _filters(question))
        except Exception:
            # Graceful degradation: escalate, never 500 / never invent data.
            connector_down = True
            store.audit(tenant_id, f"employee:{employee['id']}",
                        "connector.unavailable",
                        {"connector_id": connector_row["id"]})

    wants_booking = any(w in question.lower() for w in BOOKING)
    lead, write_denied = None, False
    if wants_booking:
        if "create_lead" in employee["allowed_tools"] and employee["allow_writes"]:
            lead = store.create_lead(
                tenant_id, employee["id"],
                records[0].get("id") if records else None, contact, question,
                idempotency_key=idempotency_key)
            store.audit(tenant_id, f"employee:{employee['id']}", "lead.created",
                        {"lead_id": lead["id"], "record_id": lead["record_id"]})
        else:
            write_denied = True
            store.audit(tenant_id, f"employee:{employee['id']}", "lead.denied",
                        {"reason": "write permission not granted"})

    if records:
        lines = [_format_record(r, arabic) for r in records]
        grounded = "\n".join(lines)
        answer = (("وجدت لك:\n" if arabic else "I found:\n") + grounded)
        citations = [r.get("id") for r in records]
        escalated = False
    else:
        answer = ("ما عندي بيانات مؤكدة أجاوب بيها على سؤالك، حأصعّدك لموظف بشري."
                  if arabic else
                  "I don't have verified data to answer that; escalating to a human.")
        citations, escalated = [], True

    if lead:
        answer += ("\nتم تسجيل طلب الحجز، حنتواصل معاك." if arabic else
                   "\nYour booking request is registered; we will contact you.")
    elif write_denied:
        answer += ("\nالحجز المباشر غير مفعّل لهذا الموظف، أقدر أصعّد طلبك لفريقنا."
                   if arabic else
                   "\nDirect booking is not enabled for this employee; I can escalate.")

    rewritten = (_llm_rewrite(employee, question, answer, instructions)
                 if records else None)
    if rewritten:
        answer = rewritten
    store.log_message(tenant_id, employee["id"], question, answer, citations)
    return {"answer": answer, "citations": citations,
            "escalated": escalated, "lead": lead,
            "active_tasks": active_tasks,
            "connector_unavailable": connector_down}
