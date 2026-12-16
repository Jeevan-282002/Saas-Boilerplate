import difflib
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.contacts.models import Contact
from apps.crm.models import (
    Activity,
    Company,
    CRMChatMessage,
    CRMNote,
    CRMTask,
    Deal,
    Lead,
    PipelineStage,
)
from apps.crm.permissions import enforce_crm_quota
from apps.crm.services import (
    convert_lead_atomic,
    ensure_crm_settings,
    ensure_default_pipeline_stages,
    move_deal_stage_atomic,
    resolve_central_users_map,
)
from apps.tenants.audit import log_audit_event
from apps.tenants.models import Membership

_ENTITY_TYPO_MAP = (
    (r"\bcomp(?:nay|any|ny|anys)\b", "company"),
    (r"\bcompnaies\b", "companies"),
    (r"\bcon(?:tct|act|atct|tact)\b", "contact"),
    (r"\bcontatcs\b", "contacts"),
    (r"\bleed(s?)\b", r"lead\1"),
    (r"\bdeel(s?)\b", r"deal\1"),
    (r"\bsum(?:mery|ary)\b", "summary"),
    (r"\bdashbord\b", "dashboard"),
)

_PRONOUN_RE = re.compile(
    r"\b(?:he|she|they|him|her|them|his|hers|their|theirs|its|it|there|"
    r"this\s+(?:contact|company|lead|deal|account|record)|"
    r"that\s+(?:contact|company|lead|deal|account|record))\b",
    re.IGNORECASE,
)

_INSPECT_PREFIX_RE = re.compile(
    r"^(?:please\s+|pls\s+|can\s+you\s+|could\s+you\s+)?"
    r"(?:check|inspect|lookup|look\s+up|find|search|show|view|get|open|fetch|"
    r"pull\s+up|give\s+me|tell\s+me\s+about|details?\s+(?:of|for|on|about)|"
    r"info(?:rmation)?\s+(?:on|about|for|of)|status\s+(?:of|for)|"
    r"what\s+about|who\s+is|profile\s+(?:of|for)|summary\s+(?:of|for))\s+",
    re.IGNORECASE,
)

_POLITE_FILLER_RE = re.compile(
    r"^(?:me\s+|the\s+|a\s+|an\s+|for\s+|of\s+|about\s+|on\s+|record\s+)+",
    re.IGNORECASE,
)


def _normalize_text(text: str) -> str:
    """Normalize common keyword typos without altering emails, domains, or names."""
    normalized = re.sub(r"\s+", " ", (text or "").strip())
    for pattern, repl in _ENTITY_TYPO_MAP:
        normalized = re.sub(pattern, repl, normalized, flags=re.IGNORECASE)
    return normalized


def _parse_money(text: str) -> Decimal | None:
    """Extract monetary values such as '$25,000', '25k', or 'amount 15000.50'."""
    match = re.search(
        r"(?:amount|value|worth|revenue|est(?:imated)?|\$)\s*[:=]?\s*"
        r"(\d[\d,]*(?:\.\d+)?)\s*([kKmM])?\b",
        text,
        re.IGNORECASE,
    )
    if not match:
        match = re.search(r"\b(\d[\d,]*(?:\.\d+)?)\s*([kKmM])\b", text)
    if not match:
        return None
    raw_num = match.group(1).replace(",", "")
    suffix = (match.group(2) or "").lower()
    try:
        val = Decimal(raw_num)
    except InvalidOperation:
        return None
    if suffix == "k":
        val *= Decimal("1000")
    elif suffix == "m":
        val *= Decimal("1000000")
    return val.quantize(Decimal("0.01"))


def _parse_relative_datetime(text: str):
    """Parse natural-language due/schedule phrases into timezone-aware datetimes."""
    lower = text.lower()
    now = timezone.now()
    if "next week" in lower:
        return now + timedelta(days=7)
    if "tomorrow" in lower:
        return (now + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
    if "today" in lower:
        return now + timedelta(hours=3)
    in_days = re.search(r"\bin\s+(\d+)\s+days?\b", lower)
    if in_days:
        return now + timedelta(days=int(in_days.group(1)))
    iso_date = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
    if iso_date:
        try:
            year, month, day = (int(x) for x in iso_date.group(1).split("-"))
            return now.replace(year=year, month=month, day=day, hour=10, minute=0, second=0)
        except ValueError:
            pass
    return None


def _extract_email(text: str) -> str:
    match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
    return match.group(0).lower() if match else ""


def _extract_phone(text: str) -> str:
    match = re.search(r"(?:phone|tel|mobile|call)\s*[:=]?\s*(\+?[\d\-\s]{7,20})", text, re.I)
    if match:
        return match.group(1).strip()
    return ""


def _extract_kv(text: str, keys: tuple[str, ...]) -> str:
    stop_words = (
        r"(?:email|phone|company|domain|industry|stage|amount|value|score|"
        r"priority|due|role|title|status|source|reason|with|for|at|to|on|about)\b"
    )
    for key in keys:
        pat = rf"(?:^|\s){key}\s*[:=]?\s*[\"']([^\"']+)[\"']"
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            return m.group(1).strip()
        pat2 = rf"(?:^|\s){key}\s*[:=]?\s*(.+?)(?=\s+{stop_words}|[,;]|\.(?:\s|$)|$)"
        m2 = re.search(pat2, text, re.IGNORECASE)
        if m2:
            return m2.group(1).strip(" .,:;\"'")
    return ""


def _score_text_match(query: str, primary: str, secondaries: list[str]) -> int:
    """Rank how strongly a CRM record matches a query (multi-token + fuzzy)."""
    clean_q = (query or "").strip().lower()
    if not clean_q:
        return 0
    prim_low = (primary or "").strip().lower()
    sec_lows = [(s or "").strip().lower() for s in secondaries if s]
    combined = f"{prim_low} {' '.join(sec_lows)}".strip()
    if not combined:
        return 0

    if prim_low == clean_q or any(s == clean_q for s in sec_lows):
        return 100
    if prim_low.startswith(clean_q):
        return 95

    tokens = [t for t in re.split(r"\s+", clean_q) if t]
    if tokens and all(t in prim_low for t in tokens):
        return 92
    if tokens and all(t in combined for t in tokens):
        return 86

    if clean_q in prim_low:
        return 84
    if any(clean_q in s for s in sec_lows):
        return 76

    prim_words = [w for w in re.split(r"[\s@._-]+", prim_low) if len(w) >= 2]
    best_word_ratio = 0.0
    for q_tok in tokens:
        for word in prim_words:
            ratio = difflib.SequenceMatcher(None, q_tok, word).ratio()
            if ratio > best_word_ratio:
                best_word_ratio = ratio
    full_ratio = difflib.SequenceMatcher(None, clean_q, prim_low).ratio()
    best_ratio = max(full_ratio, best_word_ratio if len(tokens) == 1 else 0.0)
    if best_ratio >= 0.72:
        return int(60 + (best_ratio - 0.72) * 80)
    return 0


def _fuzzy_match_record(records: list[Any], name_getter, query: str):
    """Find best matching tenant record using multi-token and fuzzy scoring."""
    clean_q = (query or "").strip()
    if not clean_q or not records:
        return None
    scored: list[tuple[int, Any]] = []
    for rec in records:
        name = name_getter(rec) or ""
        score = _score_text_match(clean_q, name, [])
        if score >= 62:
            scored.append((score, rec))
    if scored:
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return scored[0][1]

    names = [name_getter(r) for r in records]
    close = difflib.get_close_matches(clean_q, names, n=1, cutoff=0.55)
    if close:
        target = close[0]
        for r in records:
            if name_getter(r) == target:
                return r
    return None


def _entity_card(entity_type: str, obj) -> dict[str, Any]:
    if entity_type == "company":
        return {
            "kind": "entity",
            "entity_type": "company",
            "entity_id": obj.pk,
            "section": "companies",
            "title": obj.name,
            "subtitle": obj.domain or obj.industry or "Company",
            "badge": obj.company_size or "Company",
        }
    if entity_type == "contact":
        full_name = f"{obj.first_name} {obj.last_name}".strip()
        return {
            "kind": "entity",
            "entity_type": "contact",
            "entity_id": obj.pk,
            "section": "contacts",
            "title": full_name,
            "subtitle": obj.email or obj.company or "Contact",
            "badge": f"Contact · {obj.lifecycle_stage}",
        }
    if entity_type == "lead":
        full_name = f"{obj.first_name} {obj.last_name}".strip()
        return {
            "kind": "entity",
            "entity_type": "lead",
            "entity_id": obj.pk,
            "section": "leads",
            "title": full_name,
            "subtitle": obj.company_name or obj.email or "Lead",
            "badge": f"Lead · {obj.status} ({obj.score})",
        }
    if entity_type == "deal":
        return {
            "kind": "entity",
            "entity_type": "deal",
            "entity_id": obj.pk,
            "section": "deals",
            "title": obj.title,
            "subtitle": f"{obj.currency} {obj.amount:,.2f}",
            "badge": obj.stage.name if getattr(obj, "stage", None) else "Deal",
        }
    return {
        "kind": "navigate",
        "section": "activities",
        "title": obj.title,
        "subtitle": f"Priority: {obj.priority}",
        "badge": obj.status,
    }


def _find_mentioned_entity(text: str, tenant_db: str) -> tuple[str | None, Any]:
    """Identify any Contact, Company, Lead, or Deal mentioned in natural language."""
    deals = list(Deal.objects.using(tenant_db).filter(is_archived=False).select_related("stage"))
    contacts = list(Contact.objects.using(tenant_db).filter(is_archived=False))
    companies = list(Company.objects.using(tenant_db).filter(is_archived=False))
    leads = list(Lead.objects.using(tenant_db).all())

    candidates: list[tuple[int, str, Any]] = []
    lower = text.lower()
    for c in contacts:
        full = f"{c.first_name} {c.last_name}".strip().lower()
        if full and full in lower:
            candidates.append((len(full) + 10, "contact", c))
        elif c.email and c.email.lower() in lower:
            candidates.append((len(c.email) + 10, "contact", c))
        elif (
            c.first_name
            and len(c.first_name) >= 3
            and re.search(rf"\b{re.escape(c.first_name.lower())}\b", lower)
        ):
            candidates.append((len(c.first_name), "contact", c))
    for comp in companies:
        cname = comp.name.strip().lower()
        first_word = cname.split()[0] if cname.split() else ""
        if cname and cname in lower:
            candidates.append((len(cname) + 10, "company", comp))
        elif comp.domain and comp.domain.lower() in lower:
            candidates.append((len(comp.domain) + 8, "company", comp))
        elif len(first_word) >= 4 and re.search(rf"\b{re.escape(first_word)}\b", lower):
            candidates.append((len(first_word), "company", comp))
    for d in deals:
        dtitle = d.title.strip().lower()
        if dtitle and dtitle in lower:
            candidates.append((len(dtitle) + 10, "deal", d))
    for lead in leads:
        lfull = f"{lead.first_name} {lead.last_name}".strip().lower()
        if lfull and lfull in lower:
            candidates.append((len(lfull) + 10, "lead", lead))
        elif (
            lead.first_name
            and len(lead.first_name) >= 3
            and re.search(rf"\b{re.escape(lead.first_name.lower())}\b", lower)
        ):
            candidates.append((len(lead.first_name), "lead", lead))

    if not candidates:
        return None, None
    candidates.sort(key=lambda row: row[0], reverse=True)
    _, kind, obj = candidates[0]
    return kind, obj


class CRMChatbotService:
    """Stateful conversational CRM assistant operating strictly inside one tenant DB."""

    DEFAULT_SUGGESTIONS = [
        "Show me CRM summary",
        "List hot leads",
        "What are my overdue tasks?",
        "Create deal Cloud Sync amount 15000",
    ]

    def __init__(self, tenant, user, membership, request=None):
        self.tenant = tenant
        self.tenant_db = tenant.database_alias
        self.user = user
        self.membership = membership
        self.request = request
        self.is_viewer = membership.role == Membership.Role.VIEWER

    def process(self, message: str) -> dict[str, Any]:
        raw = (message or "").strip()
        if not raw:
            raise ValidationError({"message": "Message cannot be empty."})

        text = _normalize_text(raw)
        lower = text.lower()
        result = self._route_intent(text, lower)
        return {
            "reply": result["reply"],
            "intent": result["intent"],
            "mutated": result.get("mutated", False),
            "cards": result.get("cards", []),
            "suggestions": result.get("suggestions", self.DEFAULT_SUGGESTIONS),
        }

    def _viewer_blocked(self, action_desc: str) -> dict[str, Any]:
        return {
            "intent": "rbac_blocked",
            "mutated": False,
            "reply": (
                f"You currently have **Viewer (read-only)** access in **{self.tenant.name}**, "
                f"so I cannot {action_desc}. Ask an organization Admin or Owner for Member access, "
                "or ask me to summarize metrics, inspect records, or show reports."
            ),
            "cards": [],
            "suggestions": ["Show me CRM summary", "Show team performance", "List all deals"],
        }

    def _get_last_context_entity(self) -> tuple[str | None, Any]:
        """Resolve the most recently referenced Contact/Company/Lead/Deal in this chat."""
        recent = list(
            CRMChatMessage.objects.using(self.tenant_db)
            .filter(user_id=self.user.pk, role=CRMChatMessage.Role.ASSISTANT)
            .order_by("-created_at", "-id")[:6]
        )
        model_map = {
            "contact": Contact.objects.using(self.tenant_db).filter(is_archived=False),
            "company": Company.objects.using(self.tenant_db).filter(is_archived=False),
            "lead": Lead.objects.using(self.tenant_db).all(),
            "deal": Deal.objects.using(self.tenant_db)
            .filter(is_archived=False)
            .select_related("stage", "company", "primary_contact"),
        }
        for msg in recent:
            for card in msg.cards or []:
                etype = card.get("entity_type")
                eid = card.get("entity_id")
                if card.get("kind") == "entity" and etype in model_map and eid:
                    obj = model_map[etype].filter(pk=eid).first()
                    if obj is not None:
                        return etype, obj
        return None, None

    def _resolve_entity_with_context(self, text: str) -> tuple[str | None, Any]:
        """Resolve explicit entity mention first, else use active conversation context."""
        kind, obj = _find_mentioned_entity(text, self.tenant_db)
        if kind and obj:
            return kind, obj
        if _PRONOUN_RE.search(text) or ":" in text:
            return self._get_last_context_entity()
        return None, None

    def _route_intent(self, text: str, lower: str) -> dict[str, Any]:
        small_talk = self._handle_small_talk(lower)
        if small_talk is not None:
            return small_talk

        if lower in {"help", "?", "what can you do", "what can you do?"} or (
            "help" in lower and len(lower.split()) <= 5
        ):
            return self._handle_help()

        if re.search(r"\bconvert\b", lower) and (
            "lead" in lower or _PRONOUN_RE.search(lower) or len(lower.split()) <= 5
        ):
            return self._handle_convert_lead(text)

        if re.search(r"\b(move|change|mark|win|won|lose|lost|set)\b", lower) and (
            "deal" in lower
            or "stage" in lower
            or "closed won" in lower
            or "closed lost" in lower
        ):
            if "show" not in lower and "list" not in lower and "how" not in lower:
                return self._handle_move_deal(text)

        if re.search(r"^(?:update|edit|change|set)\s+(contact|company|lead)\b", lower):
            return self._handle_update_entity(text, lower)

        if re.search(r"\b(complete|finish|done|close)\b", lower) and "task" in lower:
            return self._handle_complete_task(text)

        if re.search(r"^(?:add\s+|create\s+|take\s+)?note\b", lower) or re.search(
            r"\badd\s+(?:a\s+)?note\b", lower
        ):
            return self._handle_add_note(text)

        act_pat = r"\b(log|schedule|record)\s+(?:a\s+)?(call|meeting|email|demo|follow.?up)\b"
        if re.search(act_pat, lower):
            return self._handle_log_activity(text)

        if re.search(r"\bremind\s+me\b", lower) or re.search(
            r"\b(add|create|new|make)\s+(?:an?\s+)?(?:urgent|high|low|medium)?\s*task\b",
            lower,
        ):
            return self._handle_create_task(text)

        if re.search(r"\b(add|create|new|make)\s+(?:a\s+)?company\b", lower):
            return self._handle_create_company(text)
        if re.search(r"\b(add|create|new|make)\s+(?:a\s+)?contact\b", lower):
            return self._handle_create_contact(text)
        if re.search(r"\b(add|create|new|make)\s+(?:a\s+)?lead\b", lower):
            return self._handle_create_lead(text)
        if re.search(r"\b(add|create|new|make)\s+(?:a\s+)?deal\b", lower):
            return self._handle_create_deal(text)

        if any(
            kw in lower
            for kw in (
                "what should i do",
                "my priorities",
                "today's priorities",
                "todays priorities",
                "focus today",
                "on my plate",
                "what's next",
                "whats next",
                "next step",
            )
        ):
            return self._handle_priorities()

        report_kws = (
            "leaderboard",
            "team performance",
            "lead source",
            "best source",
            "conversion rate",
            "win rate",
            "report",
            "analytics",
        )
        if any(kw in lower for kw in report_kws):
            return self._handle_reports()

        summary_kws = (
            "summary",
            "overview",
            "briefing",
            "dashboard",
            "how much revenue",
            "won revenue",
            "pipeline value",
            "forecast",
            "stats",
            "metrics",
        )
        if any(kw in lower for kw in summary_kws) and not _PRONOUN_RE.search(lower):
            if not re.search(r"\b(?:summary|overview)\s+(?:of|for)\s+\w+", lower):
                return self._handle_dashboard_summary()

        if "how many" in lower and not any(
            prep in lower for prep in (" at ", " for ", " with ", " in ", " does ")
        ):
            return self._handle_dashboard_summary()

        if re.search(r"\bnotes?\s+(?:on|for|about|of)\b", lower) or re.search(
            r"\b(?:last|latest|recent|all|show|list|check|get|view)\s+notes?\b", lower
        ) or lower in {"note", "notes"}:
            return self._handle_entity_notes(text, lower)

        if any(
            kw in lower
            for kw in (
                "overdue",
                "my tasks",
                "open tasks",
                "pending tasks",
                "last task",
                "latest task",
            )
        ) or lower in {"task", "tasks"} or (
            "task" in lower and any(w in lower for w in ("list", "show", "what", "get", "check"))
        ):
            return self._handle_list_tasks(text, lower)

        if re.search(
            r"\b(?:activit(?:y|ies)|meetings?|calls?|demos?|upcoming|schedule)\b", lower
        ):
            return self._handle_list_activities(text, lower)

        # Cross-entity relational queries: "contacts at Northwind", "deals for Apex", etc.
        rel_result = self._handle_relational_query(text, lower)
        if rel_result is not None:
            return rel_result

        # Multi-turn follow-up using pronouns: "what are his deals?", "which company is he in?"
        if _PRONOUN_RE.search(lower):
            ctx_result = self._handle_contextual_followup(lower)
            if ctx_result is not None:
                return ctx_result

        # Superlative / recency queries: "last contact", "biggest deal", "latest company"
        sup_result = self._handle_superlative_lookup(lower)
        if sup_result is not None:
            return sup_result

        if re.search(r"^(?:memory\s+search|recall)\s+(.+)$", lower):
            return self._handle_ai_memory_query(text)

        if any(kw in lower for kw in ("at risk", "at-risk", "health risk", "health score")):
            return self._handle_ai_risks_query()

        # List all/filtered entities vs check/inspect specific entity
        scoped_type, clean_query, explicit_inspect = self._parse_lookup_intent(text, lower)
        if scoped_type and not clean_query:
            return self._handle_list_entities(lower)
        if clean_query:
            return self._handle_smart_lookup(clean_query, scoped_type, explicit_inspect)

        if any(e in lower for e in ("compan", "contact", "lead", "deal", "stage", "pipeline")):
            return self._handle_list_entities(lower)

        return self._handle_help()

    def _handle_ai_memory_query(self, text: str) -> dict[str, Any]:
        query = re.sub(r"^(?:memory\s+search|recall)\s+", "", text, flags=re.IGNORECASE).strip()
        try:
            from apps.crm_ai.memory import semantic_search_memory

            matches = semantic_search_memory(self.tenant, query, top_k=3, user=self.user)
        except Exception:
            matches = []
        if not matches:
            return {
                "intent": "ai_memory_search",
                "reply": f'No indexed customer memories matched **"{query}"** yet.',
                "cards": [
                    {
                        "kind": "navigate",
                        "section": "ai-dashboard",
                        "title": "AI Command Center",
                        "subtitle": "Index customer memories",
                        "badge": "AI",
                    }
                ],
            }
        lines = [f'### Customer Memory Matches for "{query}"']
        for m in matches:
            lines.append(
                f"- **{m['title']}** ({m['entity_type']} #{m['entity_id']} · "
                f"sim {m['similarity_score']}): {m['summary'][:140]}"
            )
        return {
            "intent": "ai_memory_search",
            "reply": "\n".join(lines),
            "cards": [
                {
                    "kind": "entity",
                    "entity_type": m["entity_type"],
                    "entity_id": m["entity_id"],
                    "section": {
                        "contact": "contacts",
                        "company": "companies",
                        "lead": "leads",
                        "deal": "deals",
                    }.get(m["entity_type"], "dashboard"),
                    "title": m["title"],
                    "subtitle": m["summary"][:80],
                    "badge": f"Sim {m['similarity_score']}",
                }
                for m in matches
            ],
        }

    def _handle_ai_risks_query(self) -> dict[str, Any]:
        try:
            from apps.crm_ai.models import CustomerHealthScore

            risks = list(
                CustomerHealthScore.objects.using(self.tenant_db)
                .filter(
                    risk_level__in=[
                        CustomerHealthScore.RiskLevel.AT_RISK,
                        CustomerHealthScore.RiskLevel.CRITICAL,
                    ]
                )
                .order_by("score")[:5]
            )
        except Exception:
            risks = []
        if not risks:
            return {
                "intent": "ai_health_risks",
                "reply": (
                    "No **At Risk** or **Critical** customer health scores detected right now."
                ),
                "cards": [
                    {
                        "kind": "navigate",
                        "section": "ai-dashboard",
                        "title": "Open AI Command Center",
                        "subtitle": "Recompute health scores",
                        "badge": "AI",
                    }
                ],
            }
        lines = ["### At-Risk Relationships"]
        for r in risks:
            lines.append(
                f"- **{r.entity_label or r.entity_type}** "
                f"(`{r.score}/100` · `{r.risk_level}`): {r.ai_summary[:120]}"
            )
        return {
            "intent": "ai_health_risks",
            "reply": "\n".join(lines),
            "cards": [
                {
                    "kind": "navigate",
                    "section": "ai-dashboard",
                    "title": "View All Health Scores",
                    "subtitle": f"{len(risks)} flagged",
                    "badge": "AI",
                }
            ],
        }

    def _parse_lookup_intent(self, text: str, lower: str) -> tuple[str | None, str, bool]:
        """Determine optional target entity type, clean query string, and inspect intent."""
        cleaned = text.strip(" ?!.")
        explicit_inspect = bool(_INSPECT_PREFIX_RE.match(cleaned))
        # Apply prefix stripping repeatedly in case of e.g. "please check contact Jeevan"
        for _ in range(3):
            nxt = _INSPECT_PREFIX_RE.sub("", cleaned).strip(" ?!.")
            nxt = _POLITE_FILLER_RE.sub("", nxt).strip(" ?!.")
            if nxt == cleaned:
                break
            cleaned = nxt

        # Recognize pure plural list queries like "list all deals", "show open deals",
        # "list hot leads", "show qualified leads", "show companies", "all contacts"
        plural_list_pat = (
            r"^(?:all\s+)?"
            r"(?:hot\s+|open\s+|won\s+|lost\s+|new\s+|contacted\s+|qualified\s+|converted\s+)?"
            r"(?:companies|contacts|leads|deals|pipeline|stages)$"
        )
        if re.match(plural_list_pat, cleaned, re.IGNORECASE) or re.match(
            r"^(?:deals|leads)\s+(?:in|by|at)\s+(?:proposal|negotiation|qualification|"
            r"discovery|closed\s+won|closed\s+lost|new|contacted|qualified|hot)$",
            cleaned,
            re.IGNORECASE,
        ):
            return self._detect_entity_scope(lower), "", False

        scope_match = re.match(
            r"^(contact|contacts|company|companies|account|accounts|lead|leads|deal|deals|"
            r"person)\b(.*)$",
            cleaned,
            re.IGNORECASE,
        )
        if scope_match:
            noun = scope_match.group(1).lower()
            rest = re.sub(
                r"^(?:named|called|for|of|about|on|is|:|-)+\s*",
                "",
                scope_match.group(2).strip(),
                flags=re.IGNORECASE,
            ).strip(" ?!.")
            scope_map = {
                "contact": "contact",
                "contacts": "contact",
                "person": "contact",
                "company": "company",
                "companies": "company",
                "account": "company",
                "accounts": "company",
                "lead": "lead",
                "leads": "lead",
                "deal": "deal",
                "deals": "deal",
            }
            scoped = scope_map.get(noun)
            if not rest:
                return scoped, "", explicit_inspect
            return scoped, rest, True

        return None, cleaned, explicit_inspect

    @staticmethod
    def _detect_entity_scope(lower: str) -> str | None:
        if "compan" in lower or "account" in lower:
            return "company"
        if "contact" in lower:
            return "contact"
        if "lead" in lower:
            return "lead"
        if "deal" in lower or "pipeline" in lower or "stage" in lower:
            return "deal"
        return None

    def _search_ranked(self, query: str, scope: str | None = None) -> list[tuple[int, str, Any]]:
        """Score and rank matching entities across Contacts, Companies, Leads, and Deals."""
        results: list[tuple[int, str, Any]] = []

        if scope in (None, "company"):
            for comp in Company.objects.using(self.tenant_db).filter(is_archived=False):
                sc = _score_text_match(
                    query,
                    comp.name,
                    [comp.domain, comp.industry, comp.website, comp.phone, comp.email],
                )
                if sc >= 60:
                    results.append((sc, "company", comp))

        if scope in (None, "contact"):
            contacts = (
                Contact.objects.using(self.tenant_db)
                .filter(is_archived=False)
                .select_related("company_profile")
            )
            for c in contacts:
                full_name = f"{c.first_name} {c.last_name}".strip()
                comp_name = c.company_profile.name if c.company_profile else c.company
                sc = _score_text_match(
                    query,
                    full_name,
                    [c.email, c.phone, comp_name, c.job_title],
                )
                if sc >= 60:
                    results.append((sc, "contact", c))

        if scope in (None, "lead"):
            for lead in Lead.objects.using(self.tenant_db).all():
                full_name = f"{lead.first_name} {lead.last_name}".strip()
                sc = _score_text_match(
                    query,
                    full_name,
                    [lead.email, lead.phone, lead.company_name, lead.job_title],
                )
                if sc >= 60:
                    results.append((sc, "lead", lead))

        if scope in (None, "deal"):
            deals = (
                Deal.objects.using(self.tenant_db)
                .filter(is_archived=False)
                .select_related("stage", "company", "primary_contact")
            )
            for d in deals:
                comp_name = d.company.name if d.company else ""
                stage_name = d.stage.name if d.stage else ""
                sc = _score_text_match(query, d.title, [comp_name, stage_name])
                if sc >= 60:
                    results.append((sc, "deal", d))

        results.sort(key=lambda row: row[0], reverse=True)
        return results

    def _inspect_entity(self, kind: str, obj, prefix_note: str = "") -> dict[str, Any]:
        """Build a 360-degree CRM briefing for a single Contact, Company, Lead, or Deal."""
        if kind == "contact":
            return self._inspect_contact(obj, prefix_note)
        if kind == "company":
            return self._inspect_company(obj, prefix_note)
        if kind == "lead":
            return self._inspect_lead(obj, prefix_note)
        return self._inspect_deal(obj, prefix_note)

    def _inspect_contact(self, c: Contact, prefix_note: str = "") -> dict[str, Any]:
        full_name = f"{c.first_name} {c.last_name}".strip()
        comp_obj = c.company_profile
        comp_label = comp_obj.name if comp_obj else (c.company or "Independent")
        deals_qs = (
            Deal.objects.using(self.tenant_db)
            .filter(is_archived=False)
            .select_related("stage")
        )
        if comp_obj:
            deals = list(deals_qs.filter(primary_contact=c) | deals_qs.filter(company=comp_obj))
            # Deduplicate while preserving order
            seen = set()
            unique_deals = []
            for d in deals:
                if d.pk not in seen:
                    seen.add(d.pk)
                    unique_deals.append(d)
            deals = unique_deals
        else:
            deals = list(deals_qs.filter(primary_contact=c))

        open_tasks = list(
            CRMTask.objects.using(self.tenant_db)
            .filter(contact=c)
            .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])[:5]
        )
        notes = list(CRMNote.objects.using(self.tenant_db).filter(contact=c)[:3])
        acts = list(Activity.objects.using(self.tenant_db).filter(contact=c)[:3])

        lines = []
        if prefix_note:
            lines.append(prefix_note)
        lines.append(f"### {full_name} (Contact · `{c.lifecycle_stage}`)")
        role_txt = f" · Role: **{c.job_title}**" if c.job_title else ""
        lines.append(
            f"- **Email:** `{c.email or '—'}` · **Phone:** {c.phone or '—'}{role_txt}"
        )
        lines.append(f"- **Company:** **{comp_label}**")
        if deals:
            deal_summary = "; ".join(
                f"{d.title} ({d.currency} {d.amount:,.0f} · `{d.stage.name}`)" for d in deals[:3]
            )
            lines.append(f"- **Linked Deals ({len(deals)}):** {deal_summary}")
        else:
            lines.append("- **Linked Deals:** None yet")
        if open_tasks:
            lines.append(
                "- **Open Tasks:** "
                + "; ".join(f"#{t.pk} {t.title} (`{t.priority}`)" for t in open_tasks[:3])
            )
        if acts:
            lines.append(
                "- **Recent Activity:** "
                + "; ".join(f"{a.activity_type}: {a.subject}" for a in acts[:2])
            )
        if notes:
            lines.append(f"- **Latest Note:** *\"{notes[0].content[:120]}\"*")

        cards = [_entity_card("contact", c)]
        if comp_obj:
            cards.append(_entity_card("company", comp_obj))
        for d in deals[:2]:
            cards.append(_entity_card("deal", d))

        suggestions = [
            f"Add note on {full_name}: Followed up",
            f"Remind me to call {full_name} tomorrow",
            *(
                [f"Check company {comp_obj.name}"]
                if comp_obj
                else ["Show me CRM summary"]
            ),
        ]
        return {
            "intent": "inspect_contact",
            "reply": "\n".join(lines),
            "cards": cards,
            "suggestions": suggestions,
        }

    def _inspect_company(self, comp: Company, prefix_note: str = "") -> dict[str, Any]:
        contacts = list(
            Contact.objects.using(self.tenant_db).filter(
                is_archived=False, company_profile=comp
            )[:8]
        )
        if not contacts:
            contacts = list(
                Contact.objects.using(self.tenant_db).filter(
                    is_archived=False, company__iexact=comp.name
                )[:8]
            )
        deals = list(
            Deal.objects.using(self.tenant_db)
            .filter(is_archived=False, company=comp)
            .select_related("stage")[:8]
        )
        open_tasks = list(
            CRMTask.objects.using(self.tenant_db)
            .filter(company=comp)
            .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])[:5]
        )
        notes = list(CRMNote.objects.using(self.tenant_db).filter(company=comp)[:3])

        lines = []
        if prefix_note:
            lines.append(prefix_note)
        lines.append(f"### {comp.name} (Company)")
        lines.append(
            f"- **Domain:** `{comp.domain or '—'}` · **Industry:** {comp.industry or '—'} "
            f"· **Size:** {comp.company_size or '—'}"
        )
        if contacts:
            c_txt = ", ".join(f"{c.first_name} {c.last_name}".strip() for c in contacts[:4])
            lines.append(f"- **Contacts ({len(contacts)}):** {c_txt}")
        else:
            lines.append("- **Contacts:** None linked yet")
        if deals:
            total_amt = sum((d.amount for d in deals), Decimal("0.00"))
            d_txt = "; ".join(
                f"{d.title} (`{d.stage.name}` · {d.currency} {d.amount:,.0f})" for d in deals[:3]
            )
            lines.append(f"- **Deals ({len(deals)} · Total {total_amt:,.2f}):** {d_txt}")
        else:
            lines.append("- **Deals:** None linked yet")
        if open_tasks:
            lines.append(f"- **Open Tasks:** {len(open_tasks)} open")
        if notes:
            lines.append(f"- **Latest Note:** *\"{notes[0].content[:120]}\"*")

        cards = [_entity_card("company", comp)]
        for c in contacts[:2]:
            cards.append(_entity_card("contact", c))
        for d in deals[:2]:
            cards.append(_entity_card("deal", d))

        return {
            "intent": "inspect_company",
            "reply": "\n".join(lines),
            "cards": cards,
            "suggestions": [
                f"Create deal Expansion for {comp.name} amount 20000",
                f"Add note on {comp.name}: Checked account status",
                f"Deals for {comp.name}",
            ],
        }

    def _inspect_lead(self, lead: Lead, prefix_note: str = "") -> dict[str, Any]:
        full_name = f"{lead.first_name} {lead.last_name}".strip()
        notes = list(CRMNote.objects.using(self.tenant_db).filter(lead=lead)[:3])
        open_tasks = list(
            CRMTask.objects.using(self.tenant_db)
            .filter(lead=lead)
            .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])[:4]
        )
        lines = []
        if prefix_note:
            lines.append(prefix_note)
        lines.append(f"### {full_name} (Lead · `{lead.status}` · Score {lead.score}/100)")
        lines.append(
            f"- **Email:** `{lead.email or '—'}` · **Phone:** {lead.phone or '—'} "
            f"· **Company:** {lead.company_name or '—'}"
        )
        val_txt = f"{lead.estimated_value:,.2f}" if lead.estimated_value is not None else "—"
        lines.append(f"- **Source:** `{lead.source}` · **Est. Value:** {val_txt}")
        if open_tasks:
            lines.append(f"- **Open Tasks:** {len(open_tasks)} open")
        if notes:
            lines.append(f"- **Latest Note:** *\"{notes[0].content[:120]}\"*")

        suggestions = (
            [f"Convert lead {full_name}", f"Add note on {full_name}: Qualified interest"]
            if lead.status != Lead.Status.CONVERTED
            else ["Show me CRM summary", "List qualified leads"]
        )
        return {
            "intent": "inspect_lead",
            "reply": "\n".join(lines),
            "cards": [_entity_card("lead", lead)],
            "suggestions": suggestions,
        }

    def _inspect_deal(self, d: Deal, prefix_note: str = "") -> dict[str, Any]:
        notes = list(CRMNote.objects.using(self.tenant_db).filter(deal=d)[:3])
        open_tasks = list(
            CRMTask.objects.using(self.tenant_db)
            .filter(deal=d)
            .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])[:4]
        )
        lines = []
        if prefix_note:
            lines.append(prefix_note)
        lines.append(f"### {d.title} (Deal · `{d.stage.name}`)")
        lines.append(
            f"- **Amount:** **{d.currency} {d.amount:,.2f}** "
            f"(Weighted: {d.currency} {d.weighted_value:,.2f} at {d.probability}%)"
        )
        comp_txt = d.company.name if d.company else "Unassigned"
        contact_txt = (
            f"{d.primary_contact.first_name} {d.primary_contact.last_name}".strip()
            if d.primary_contact
            else "Unassigned"
        )
        lines.append(f"- **Company:** {comp_txt} · **Primary Contact:** {contact_txt}")
        if d.expected_close_date:
            lines.append(f"- **Expected Close:** {d.expected_close_date.isoformat()}")
        if open_tasks:
            lines.append(f"- **Open Tasks:** {len(open_tasks)} open")
        if notes:
            lines.append(f"- **Latest Note:** *\"{notes[0].content[:120]}\"*")

        cards = [_entity_card("deal", d)]
        if d.company:
            cards.append(_entity_card("company", d.company))
        if d.primary_contact:
            cards.append(_entity_card("contact", d.primary_contact))
        return {
            "intent": "inspect_deal",
            "reply": "\n".join(lines),
            "cards": cards,
            "suggestions": [
                f"Move deal {d.title} to Closed Won",
                f"Add note on {d.title}: Sent updated proposal",
                "Show open deals",
            ],
        }

    def _handle_smart_lookup(
        self, query: str, scope: str | None, explicit_inspect: bool
    ) -> dict[str, Any]:
        ranked = self._search_ranked(query, scope=scope)
        cross_notice = ""

        # If scoped lookup missed (e.g. "check contact Ananya" when Ananya is a Lead), check all!
        if not ranked and scope is not None:
            fallback = self._search_ranked(query, scope=None)
            if fallback:
                top_score, top_kind, top_obj = fallback[0]
                cross_notice = (
                    f"I didn't find a **{scope.title()}** matching **\"{query}\"**, "
                    f"but I found a matching **{top_kind.title()}**:\n"
                )
                if len(fallback) == 1 or top_score >= 82:
                    return self._inspect_entity(top_kind, top_obj, prefix_note=cross_notice)
                ranked = fallback

        if not ranked:
            return self._handle_search_empty_recovery(query, scope)

        top_score, top_kind, top_obj = ranked[0]
        if (
            len(ranked) == 1
            or explicit_inspect
            or top_score >= 86
            and (len(ranked) == 1 or ranked[0][0] - ranked[1][0] >= 10)
        ):
            res = self._inspect_entity(top_kind, top_obj, prefix_note=cross_notice)
            if len(ranked) > 1 and not explicit_inspect:
                res["cards"] = res["cards"][:2] + [_entity_card(k, o) for _, k, o in ranked[1:4]]
            return res

        cards = [_entity_card(k, o) for _, k, o in ranked[:6]]
        lines = [f"Found **{len(ranked)}** matching CRM record(s) for **\"{query}\"**:"]
        for card in cards:
            lines.append(f"- **{card['title']}** ({card['badge']} · {card['subtitle']})")
        return {
            "intent": "search",
            "reply": "\n".join(lines),
            "cards": cards,
            "suggestions": [
                f"Check {cards[0]['entity_type']} {cards[0]['title']}",
                "Show me CRM summary",
            ],
        }

    def _handle_relational_query(self, text: str, lower: str) -> dict[str, Any] | None:
        """Handle relational queries such as 'contacts at Northwind' or 'deals for Apex'."""
        comp_contacts_m = re.search(
            r"\b(?:contacts?|people|employees|who\s+works?)\s+(?:at|in|for|of|from)\s+(.+)$",
            lower,
        )
        if comp_contacts_m:
            target = comp_contacts_m.group(1).strip(" ?.")
            comp = self._resolve_company_or_context(target)
            if not comp:
                return {
                    "intent": "search_empty",
                    "reply": f"I couldn't find a company matching **\"{target}\"**.",
                }
            rows = list(
                Contact.objects.using(self.tenant_db)
                .filter(is_archived=False, company_profile=comp)
            )
            if not rows:
                rows = list(
                    Contact.objects.using(self.tenant_db).filter(
                        is_archived=False, company__iexact=comp.name
                    )
                )
            if not rows:
                return {
                    "intent": "list_contacts",
                    "reply": f"**{comp.name}** has no contacts linked yet.",
                    "cards": [_entity_card("company", comp)],
                }
            lines = [f"**Contacts at {comp.name} ({len(rows)}):**"] + [
                f"- **{c.first_name} {c.last_name}** ({c.email or 'no email'})" for c in rows
            ]
            return {
                "intent": "list_contacts",
                "reply": "\n".join(lines),
                "cards": [_entity_card("contact", c) for c in rows[:5]],
            }

        deals_rel_m = re.search(
            r"\b(?:deals?|pipeline|revenue)\s+(?:at|for|with|of|from)\s+(.+)$",
            lower,
        )
        if deals_rel_m and "for me" not in lower:
            target = deals_rel_m.group(1).strip(" ?.")
            kind, obj = self._resolve_named_or_context_entity(target)
            if not obj:
                return {
                    "intent": "search_empty",
                    "reply": f"I couldn't find a company or contact matching **\"{target}\"**.",
                }
            qs = (
                Deal.objects.using(self.tenant_db)
                .filter(is_archived=False)
                .select_related("stage")
            )
            if kind == "company":
                qs = qs.filter(company=obj)
            elif kind == "contact":
                qs = qs.filter(primary_contact=obj)
            elif kind == "deal":
                return self._inspect_deal(obj)
            else:
                qs = qs.none()
            rows = list(qs[:10])
            if not rows:
                return {
                    "intent": "list_deals",
                    "reply": f"No active deals linked to **{obj}** yet.",
                    "cards": [_entity_card(kind, obj)],
                }
            lines = [f"**Deals for {obj} ({len(rows)}):**"] + [
                f"- **{d.title}** — {d.currency} {d.amount:,.2f} (`{d.stage.name}`)"
                for d in rows
            ]
            return {
                "intent": "list_deals",
                "reply": "\n".join(lines),
                "cards": [_entity_card("deal", d) for d in rows[:5]],
            }
        return None

    def _handle_contextual_followup(self, lower: str) -> dict[str, Any] | None:
        """Use recent chat context to answer pronoun questions like 'what are his deals?'."""
        kind, obj = self._get_last_context_entity()
        if not kind or not obj:
            return None

        if any(w in lower for w in ("note", "notes")):
            notes = list(CRMNote.objects.using(self.tenant_db).filter(**{kind: obj})[:5])
            if not notes:
                return {
                    "intent": "list_notes",
                    "reply": f"No notes recorded on **{obj}** yet.",
                    "cards": [_entity_card(kind, obj)],
                }
            lines = [f"**Notes on {obj} ({len(notes)}):**"] + [
                f"- {n.content}" for n in notes
            ]
            return {
                "intent": "list_notes",
                "reply": "\n".join(lines),
                "cards": [_entity_card(kind, obj)],
            }

        if any(w in lower for w in ("deal", "deals", "pipeline")):
            qs = (
                Deal.objects.using(self.tenant_db)
                .filter(is_archived=False)
                .select_related("stage")
            )
            if kind == "company":
                qs = qs.filter(company=obj)
            elif kind == "contact":
                qs = qs.filter(primary_contact=obj)
            elif kind == "deal":
                return self._inspect_deal(obj)
            else:
                qs = qs.none()
            deals = list(qs[:10])
            if not deals:
                return {
                    "intent": "list_deals",
                    "reply": f"No active deals found for **{obj}**.",
                    "cards": [_entity_card(kind, obj)],
                }
            lines = [f"**Deals for {obj} ({len(deals)}):**"] + [
                f"- **{d.title}** — {d.currency} {d.amount:,.2f} (`{d.stage.name}`)"
                for d in deals
            ]
            return {
                "intent": "list_deals",
                "reply": "\n".join(lines),
                "cards": [_entity_card("deal", d) for d in deals[:5]],
            }

        if kind == "contact" and any(w in lower for w in ("company", "work", "employer")):
            if obj.company_profile:
                return self._inspect_company(obj.company_profile)
            return {
                "intent": "inspect_contact",
                "reply": f"**{obj}** is listed with company **{obj.company or 'Unassigned'}**.",
                "cards": [_entity_card("contact", obj)],
            }

        if kind == "company" and any(w in lower for w in ("contact", "people", "work", "who")):
            return self._handle_relational_query(
                f"contacts at {obj.name}", f"contacts at {obj.name.lower()}"
            )

        return self._inspect_entity(kind, obj)

    def _resolve_company_or_context(self, hint: str):
        if _PRONOUN_RE.search(hint):
            kind, obj = self._get_last_context_entity()
            if kind == "company":
                return obj
            if kind == "contact" and obj.company_profile:
                return obj.company_profile
        ranked = self._search_ranked(hint, scope="company")
        return ranked[0][2] if ranked else None

    def _resolve_named_or_context_entity(self, hint: str) -> tuple[str | None, Any]:
        if _PRONOUN_RE.search(hint):
            return self._get_last_context_entity()
        ranked = self._search_ranked(hint, scope=None)
        if ranked:
            return ranked[0][1], ranked[0][2]
        return None, None

    def _handle_superlative_lookup(self, lower: str) -> dict[str, Any] | None:
        """Handle queries like 'biggest deal', 'last contact', or 'latest company'."""
        match = re.search(
            r"\b(last|latest|recent|newest|biggest|largest|highest|top)\s+"
            r"(contact|company|account|lead|deal)\b",
            lower,
        )
        if not match:
            return None
        qualifier, noun = match.group(1), match.group(2)
        is_top_value = qualifier in {"biggest", "largest", "highest", "top"}

        if noun in {"company", "account"}:
            order = ("-annual_revenue", "-created_at") if is_top_value else ("-created_at", "-id")
            obj = (
                Company.objects.using(self.tenant_db)
                .filter(is_archived=False)
                .order_by(*order)
                .first()
            )
            return (
                self._inspect_company(obj)
                if obj
                else {"intent": "list_companies", "reply": "No companies exist yet."}
            )
        if noun == "contact":
            obj = (
                Contact.objects.using(self.tenant_db)
                .filter(is_archived=False)
                .order_by("-created_at", "-id")
                .first()
            )
            return (
                self._inspect_contact(obj)
                if obj
                else {"intent": "list_contacts", "reply": "No contacts exist yet."}
            )
        if noun == "lead":
            order = ("-score", "-created_at") if is_top_value else ("-created_at", "-id")
            obj = Lead.objects.using(self.tenant_db).order_by(*order).first()
            return (
                self._inspect_lead(obj)
                if obj
                else {"intent": "list_leads", "reply": "No leads exist yet."}
            )
        order = ("-amount", "-created_at") if is_top_value else ("-created_at", "-id")
        obj = (
            Deal.objects.using(self.tenant_db)
            .filter(is_archived=False)
            .select_related("stage")
            .order_by(*order)
            .first()
        )
        return (
            self._inspect_deal(obj)
            if obj
            else {"intent": "list_deals", "reply": "No deals exist yet."}
        )

    def _handle_entity_notes(self, text: str, lower: str = "") -> dict[str, Any]:
        kind, obj = self._resolve_entity_with_context(text)
        if not kind or not obj:
            if any(
                w in lower
                for w in ("last", "latest", "recent", "all", "show", "list", "check", "view")
            ) or lower in {"note", "notes"}:
                limit = 1 if ("last" in lower or "latest" in lower) else 8
                notes = list(
                    CRMNote.objects.using(self.tenant_db).order_by("-created_at", "-id")[:limit]
                )
                if not notes:
                    return {"intent": "list_notes", "reply": "No notes have been recorded yet."}
                label = "Latest Note" if limit == 1 else f"Recent Notes ({len(notes)})"
                lines = [f"**{label}:**"] + [
                    f"- {n.content} ({n.created_at.strftime('%Y-%m-%d %H:%M')})" for n in notes
                ]
                return {"intent": "list_notes", "reply": "\n".join(lines)}
            return {
                "intent": "list_notes_missing",
                "reply": "Tell me which Contact, Company, Lead, or Deal you want notes for.",
            }
        notes = list(CRMNote.objects.using(self.tenant_db).filter(**{kind: obj})[:8])
        if not notes:
            return {
                "intent": "list_notes",
                "reply": f"No notes recorded on **{obj}** yet.",
                "cards": [_entity_card(kind, obj)],
                "suggestions": [f"Add note on {obj}: Follow up next week"],
            }
        lines = [f"**Notes on {obj} ({len(notes)}):**"] + [
            f"- {n.content} ({n.created_at.strftime('%Y-%m-%d')})" for n in notes
        ]
        return {
            "intent": "list_notes",
            "reply": "\n".join(lines),
            "cards": [_entity_card(kind, obj)],
        }

    def _handle_update_entity(self, text: str, lower: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("update CRM records")

        scope_m = re.match(r"^(?:update|edit|change|set)\s+(contact|company|lead)\b", lower)
        scope = scope_m.group(1) if scope_m else None
        raw_hint = re.sub(
            r"^(?:update|edit|change|set)\s+(?:contact|company|lead)\s+",
            "",
            text,
            flags=re.IGNORECASE,
        )
        name_hint = re.split(
            r"\s+(?:phone|tel|mobile|email|industry|domain|title|role|score|status)\b",
            raw_hint,
            flags=re.IGNORECASE,
        )[0].strip(" .,:;\"'")
        kind, obj = None, None
        if name_hint and not _PRONOUN_RE.fullmatch(name_hint):
            ranked = self._search_ranked(name_hint, scope=scope)
            if ranked:
                kind, obj = ranked[0][1], ranked[0][2]
        if not obj:
            ctx_kind, ctx_obj = self._get_last_context_entity()
            if ctx_obj and (scope is None or ctx_kind == scope):
                kind, obj = ctx_kind, ctx_obj
        if not obj or not kind:
            return {
                "intent": "update_not_found",
                "reply": f"I couldn't identify which {scope or 'record'} you want to update.",
            }

        changed: list[str] = []
        if kind == "contact":
            email = _extract_email(text)
            phone = _extract_phone(text)
            role = _extract_kv(text, ("title", "role"))
            if email:
                obj.email = email
                changed.append(f"email `{email}`")
            if phone:
                obj.phone = phone[:50]
                changed.append(f"phone `{obj.phone}`")
            if role:
                obj.job_title = role[:120]
                changed.append(f"role **{obj.job_title}**")
            if not changed:
                return {
                    "intent": "update_missing_fields",
                    "reply": (
                        f"Tell me what to update on **{obj}**, e.g. "
                        f'*\"Update contact {obj} phone 9876543210\"* or `email` / `role`.'
                    ),
                }
            obj.save(using=self.tenant_db)
        elif kind == "company":
            domain = _extract_kv(text, ("domain",)).lower()
            industry = _extract_kv(text, ("industry",))
            if domain:
                obj.domain = domain[:255]
                changed.append(f"domain `{obj.domain}`")
            if industry:
                obj.industry = industry[:100]
                changed.append(f"industry **{obj.industry}**")
            if not changed:
                return {
                    "intent": "update_missing_fields",
                    "reply": (
                        f"Tell me what to update on **{obj}**, e.g. "
                        f'*\"Update company {obj} industry FinTech\"*.'
                    ),
                }
            obj.save(using=self.tenant_db)
        else:
            score_m = re.search(r"\bscore\s*[:=]?\s*(\d{1,3})\b", text, re.IGNORECASE)
            if score_m:
                obj.score = min(100, max(0, int(score_m.group(1))))
                changed.append(f"score {obj.score}")
            for st in Lead.Status.values:
                if re.search(rf"\b{st}\b", lower):
                    obj.status = st
                    changed.append(f"status `{st}`")
                    break
            if not changed:
                return {
                    "intent": "update_missing_fields",
                    "reply": f"Specify a lead status or score to update on **{obj}**.",
                }
            obj.save(using=self.tenant_db)

        log_audit_event(
            tenant=self.tenant,
            action=f"crm.{kind}.updated",
            resource_type=kind,
            resource_id=obj.pk,
            actor=self.user,
            metadata={"changed": changed, "via": "chatbot"},
            request=self.request,
        )
        return {
            "intent": f"update_{kind}",
            "mutated": True,
            "reply": f"Updated {kind} **{obj}** ({', '.join(changed)}).",
            "cards": [_entity_card(kind, obj)],
        }

    def _handle_small_talk(self, lower: str) -> dict[str, Any] | None:
        clean = lower.strip(" ?!.")
        greeting_phrases = {
            "hi",
            "hello",
            "hey",
            "hii",
            "helo",
            "good morning",
            "good afternoon",
            "good evening",
            "how are you",
            "how r u",
            "hows it going",
            "how's it going",
            "whats up",
            "what's up",
        }
        thanks_phrases = {
            "thanks",
            "thank you",
            "thank u",
            "thx",
            "ty",
            "great",
            "awesome",
            "nice",
            "perfect",
            "cool",
            "ok",
            "okay",
            "got it",
            "sounds good",
        }
        bye_phrases = {"bye", "goodbye", "see you", "see ya", "talk soon", "done"}

        if clean in thanks_phrases:
            return {
                "intent": "small_talk",
                "reply": (
                    f"You're welcome, **{self.user.username}**! Let me know whenever you want "
                    "to check an account, update a deal, or review your follow-up tasks."
                ),
                "suggestions": [
                    "Show me CRM summary",
                    "What should I do next?",
                    "Show last activity",
                ],
            }
        if clean in bye_phrases:
            return {
                "intent": "small_talk",
                "reply": (
                    "Have a productive rest of your day! Everything you updated is saved cleanly "
                    f"in your **{self.tenant.name}** workspace."
                ),
                "suggestions": ["Show me CRM summary"],
            }
        if clean in greeting_phrases or any(
            clean.startswith(p) for p in ("hi ", "hello ", "hey ", "good morning", "good evening")
        ):
            cur = ensure_crm_settings(self.tenant_db).default_currency
            open_deals = list(
                Deal.objects.using(self.tenant_db)
                .filter(is_archived=False, stage__stage_type=PipelineStage.StageType.OPEN)
            )
            open_val = sum((d.amount for d in open_deals), Decimal("0.00"))
            open_tasks = (
                CRMTask.objects.using(self.tenant_db)
                .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])
                .count()
            )
            return {
                "intent": "greeting",
                "reply": (
                    f"Hi **{self.user.username}** — ready to help with **{self.tenant.name}**.\n\n"
                    f"Right now you have **{len(open_deals)} open deal(s)** "
                    f"(**{cur} {open_val:,.2f}**) and **{open_tasks} open task(s)**. "
                    "Ask me to inspect any contact or company, check pipeline revenue, "
                    "or run actions."
                ),
                "suggestions": [
                    "Show me CRM summary",
                    "What should I do next?",
                    "List contacts",
                    "List companies",
                ],
            }
        return None

    def _handle_priorities(self) -> dict[str, Any]:
        """Recommend actionable next steps from overdue tasks, hot leads, and open deals."""
        now = timezone.now()
        overdue = list(
            CRMTask.objects.using(self.tenant_db)
            .filter(due_at__lt=now)
            .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])[:3]
        )
        open_tasks = list(
            CRMTask.objects.using(self.tenant_db)
            .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])[:3]
        )
        hot_lead = (
            Lead.objects.using(self.tenant_db)
            .exclude(status=Lead.Status.CONVERTED)
            .order_by("-score", "-created_at")
            .first()
        )
        top_deal = (
            Deal.objects.using(self.tenant_db)
            .filter(is_archived=False, stage__stage_type=PipelineStage.StageType.OPEN)
            .select_related("stage")
            .order_by("-amount")
            .first()
        )

        lines = [f"### Recommended Focus for {self.tenant.name}"]
        cards: list[dict[str, Any]] = []
        suggestions: list[str] = []

        if overdue:
            lines.append(
                f"- **Urgent Tasks:** You have **{len(overdue)} overdue task(s)** — start with "
                f"**#{overdue[0].pk} {overdue[0].title}**."
            )
            suggestions.append(f"Complete task #{overdue[0].pk}")
        elif open_tasks:
            lines.append(
                f"- **Next Task:** **#{open_tasks[0].pk} {open_tasks[0].title}** "
                f"(`{open_tasks[0].priority}` priority)."
            )
            suggestions.append(f"Complete task #{open_tasks[0].pk}")
        else:
            lines.append("- **Tasks:** You're all caught up on follow-up tasks.")

        if hot_lead:
            lead_name = f"{hot_lead.first_name} {hot_lead.last_name}".strip()
            lines.append(
                f"- **Top Unconverted Lead:** **{lead_name}** (`{hot_lead.status}` · "
                f"score **{hot_lead.score}/100**)."
            )
            cards.append(_entity_card("lead", hot_lead))
            suggestions.append(f"Convert lead {lead_name}")

        if top_deal:
            lines.append(
                f"- **Biggest Active Deal:** **{top_deal.title}** — "
                f"**{top_deal.currency} {top_deal.amount:,.2f}** in `{top_deal.stage.name}`."
            )
            cards.append(_entity_card("deal", top_deal))
            suggestions.append(f"Check deal {top_deal.title}")

        return {
            "intent": "priorities",
            "reply": "\n".join(lines),
            "cards": cards,
            "suggestions": suggestions or self.DEFAULT_SUGGESTIONS,
        }

    def _handle_search_empty_recovery(self, query: str, scope: str | None) -> dict[str, Any]:
        """Offer existing records and a helpful next step instead of a dead-end message."""
        cards: list[dict[str, Any]] = []
        if scope in (None, "contact"):
            for c in Contact.objects.using(self.tenant_db).filter(is_archived=False)[:3]:
                cards.append(_entity_card("contact", c))
        if scope in (None, "company") and len(cards) < 4:
            for comp in Company.objects.using(self.tenant_db).filter(is_archived=False)[:3]:
                cards.append(_entity_card("company", comp))
        if scope == "deal":
            for d in (
                Deal.objects.using(self.tenant_db)
                .filter(is_archived=False)
                .select_related("stage")[:3]
            ):
                cards.append(_entity_card("deal", d))
        if scope == "lead":
            for lead in Lead.objects.using(self.tenant_db).all()[:3]:
                cards.append(_entity_card("lead", lead))

        scope_label = f"{scope} " if scope else ""
        if cards:
            reply = (
                f"I couldn't find any {scope_label}record matching **\"{query}\"** in "
                f"**{self.tenant.name}**.\n"
                "Did you mean one of your active records below, or would you like me to create it?"
            )
        else:
            reply = (
                f"I didn't find any {scope_label}records matching **\"{query}\"** yet. "
                "You can ask me to create one anytime."
            )

        suggestions = ["Show me CRM summary", "List contacts", "List companies"]
        if scope == "contact" and not _PRONOUN_RE.search(query):
            suggestions.insert(0, f"Add contact {query}")
        elif scope == "company" and not _PRONOUN_RE.search(query):
            suggestions.insert(0, f"Add company {query}")
        return {
            "intent": "search_empty",
            "reply": reply,
            "cards": cards[:4],
            "suggestions": suggestions,
        }

    def _handle_help(self) -> dict[str, Any]:
        reply = (
            f"Hi **{self.user.username}**! I'm your **SaaSForge CRM Assistant** for "
            f"**{self.tenant.name}**.\n\n"
            "Try asking me anything naturally:\n"
            "- **Check & Inspect:** *\"Check contact Jeevan\"*, "
            "*\"Check company Vishleshan\"*, *\"Who works at Northwind?\"*\n"
            "- **Insights & Reports:** *\"Show me CRM summary\"*, "
            "*\"What are my overdue tasks?\"*, *\"Show team performance\"*\n"
            "- **Create & Update:** *\"Add company Nova AI domain nova.ai\"*, "
            "*\"Add contact Sara Khan email sara@nova.ai company Nova AI\"*, "
            "*\"Create deal Nova Rollout for Nova AI amount 20000\"*\n"
            "- **Follow-ups & Workflows:** *\"Add note on Jeevan: Interested in Q4 rollout\"*, "
            "*\"What are his deals?\"*, *\"Convert lead Ananya Deshmukh\"*, "
            "*\"Move deal Apex Core Platform Rollout to Negotiation\"*"
        )
        return {
            "intent": "help",
            "reply": reply,
            "cards": [
                {
                    "kind": "navigate",
                    "section": "dashboard",
                    "title": "Open Dashboard",
                    "subtitle": "Live KPIs & pipeline",
                    "badge": "View",
                },
                {
                    "kind": "navigate",
                    "section": "deals",
                    "title": "Open Deals Kanban",
                    "subtitle": "Drag-and-drop stages",
                    "badge": "Pipeline",
                },
            ],
            "suggestions": [
                "Show me CRM summary",
                "List contacts",
                "List companies",
                "What are my overdue tasks?",
            ],
        }

    def _handle_dashboard_summary(self) -> dict[str, Any]:
        crm_settings = ensure_crm_settings(self.tenant_db)
        cur = crm_settings.default_currency
        contacts_n = Contact.objects.using(self.tenant_db).filter(is_archived=False).count()
        companies_n = Company.objects.using(self.tenant_db).filter(is_archived=False).count()
        leads_qs = Lead.objects.using(self.tenant_db).all()
        leads_n = leads_qs.count()
        conv_leads = leads_qs.filter(status=Lead.Status.CONVERTED).count()

        deals = list(
            Deal.objects.using(self.tenant_db).filter(is_archived=False).select_related("stage")
        )
        open_deals = [d for d in deals if d.stage.stage_type == PipelineStage.StageType.OPEN]
        won_deals = [d for d in deals if d.stage.stage_type == PipelineStage.StageType.WON]
        open_val = sum((d.amount for d in open_deals), Decimal("0.00"))
        wtd_val = sum((d.weighted_value for d in open_deals), Decimal("0.00"))
        won_val = sum((d.amount for d in won_deals), Decimal("0.00"))

        now = timezone.now()
        overdue_n = (
            CRMTask.objects.using(self.tenant_db)
            .filter(due_at__lt=now)
            .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])
            .count()
        )
        open_tasks_n = (
            CRMTask.objects.using(self.tenant_db)
            .exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])
            .count()
        )
        conv_rate = round((conv_leads / leads_n) * 100, 1) if leads_n else 0.0

        reply = (
            f"### {self.tenant.name} — Live CRM Summary\n"
            f"- **Accounts & People:** {companies_n} Companies · {contacts_n} Contacts · "
            f"{leads_n} Leads ({conv_rate}% converted)\n"
            f"- **Open Pipeline ({len(open_deals)} deals):** {cur} {open_val:,.2f} "
            f"(Weighted forecast: **{cur} {wtd_val:,.2f}**)\n"
            f"- **Closed Won ({len(won_deals)} deals):** **{cur} {won_val:,.2f}**\n"
            f"- **Tasks:** {open_tasks_n} open ({overdue_n} overdue)"
        )
        return {
            "intent": "dashboard_summary",
            "reply": reply,
            "cards": [
                {
                    "kind": "navigate",
                    "section": "deals",
                    "title": "View Sales Pipeline",
                    "subtitle": f"{len(open_deals)} open deals",
                    "badge": f"{cur} {open_val:,.0f}",
                },
                {
                    "kind": "navigate",
                    "section": "activities",
                    "title": "Review Tasks & Calls",
                    "subtitle": f"{open_tasks_n} open tasks",
                    "badge": f"{overdue_n} overdue",
                },
            ],
            "suggestions": [
                "List companies",
                "List contacts",
                "List hot leads",
                "Show team performance",
            ],
        }

    def _handle_reports(self) -> dict[str, Any]:
        deals = list(
            Deal.objects.using(self.tenant_db).filter(is_archived=False).select_related("stage")
        )
        leads = list(Lead.objects.using(self.tenant_db).all())
        cur = ensure_crm_settings(self.tenant_db).default_currency

        src_stats: dict[str, list[int]] = {}
        for lead in leads:
            bucket = src_stats.setdefault(lead.source, [0, 0])
            bucket[0] += 1
            if lead.status == Lead.Status.CONVERTED:
                bucket[1] += 1

        owners = resolve_central_users_map([d.owner_id for d in deals])
        rep_totals: dict[int, list[Any]] = {}
        for d in deals:
            rec = rep_totals.setdefault(d.owner_id, [0, Decimal("0.00"), Decimal("0.00")])
            if d.stage.stage_type == PipelineStage.StageType.WON:
                rec[0] += 1
                rec[1] += d.amount
            elif d.stage.stage_type == PipelineStage.StageType.OPEN:
                rec[2] += d.amount

        lines = [f"### Analytics Snapshot ({self.tenant.name})"]
        if src_stats:
            lines.append("**Lead Sources:**")
            for src, (tot, conv) in sorted(src_stats.items(), key=lambda x: -x[1][0]):
                rate = round((conv / tot) * 100, 1) if tot else 0.0
                lines.append(f"- `{src}`: {tot} leads ({conv} converted, {rate}%)")
        if rep_totals:
            lines.append("**Team Leaderboard:**")
            for uid, (won_c, won_amt, open_amt) in sorted(
                rep_totals.items(), key=lambda x: -x[1][1]
            ):
                uname = owners.get(uid, {}).get("username", f"User #{uid}")
                lines.append(
                    f"- **{uname}**: {won_c} won ({cur} {won_amt:,.2f}) · "
                    f"Open {cur} {open_amt:,.2f}"
                )

        return {
            "intent": "reports",
            "reply": "\n".join(lines),
            "cards": [
                {
                    "kind": "navigate",
                    "section": "reports",
                    "title": "Open Reports & Charts",
                    "subtitle": "Full analytics breakdown",
                    "badge": "Reports",
                },
            ],
            "suggestions": ["Show me CRM summary", "List all deals", "List qualified leads"],
        }

    def _handle_list_tasks(self, text: str, lower: str) -> dict[str, Any]:
        now = timezone.now()
        qs = CRMTask.objects.using(self.tenant_db).all()
        kind, obj = self._resolve_entity_with_context(text)
        if kind in ("contact", "company", "lead", "deal") and obj is not None:
            qs = qs.filter(**{kind: obj})
            scope_label = f" for {obj}"
        else:
            scope_label = ""

        if "overdue" in lower:
            qs = qs.filter(due_at__lt=now).exclude(
                status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED]
            )
            label = f"Overdue Tasks{scope_label}"
        elif "completed" in lower:
            qs = qs.filter(status=CRMTask.Status.COMPLETED)
            label = f"Completed Tasks{scope_label}"
        else:
            qs = qs.exclude(status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED])
            label = f"Open Follow-Up Tasks{scope_label}"

        if "last" in lower or "latest" in lower:
            qs = qs.order_by("-created_at", "-id")
            label = f"Latest Task{scope_label}"
            tasks = list(qs[:1])
        else:
            tasks = list(qs[:10])
        if not tasks:
            return {
                "intent": "list_tasks",
                "reply": f"No **{label.lower()}** found right now.",
                "cards": [
                    {
                        "kind": "navigate",
                        "section": "activities",
                        "title": "Open Activities & Tasks",
                        "subtitle": "Manage follow-ups",
                        "badge": "0",
                    }
                ],
            }

        lines = [f"**{label} ({len(tasks)}):**"]
        for t in tasks:
            due = t.due_at.strftime("%Y-%m-%d %H:%M") if t.due_at else "No due date"
            lines.append(f"- **#{t.pk} {t.title}** (`{t.priority}` · {t.status} · due {due})")

        return {
            "intent": "list_tasks",
            "reply": "\n".join(lines),
            "cards": [_entity_card("task", t) for t in tasks[:4]],
            "suggestions": [
                f"Complete task #{tasks[0].pk}",
                "Remind me to follow up tomorrow",
                "Show me CRM summary",
            ],
        }

    def _handle_list_activities(self, text: str, lower: str) -> dict[str, Any]:
        qs = Activity.objects.using(self.tenant_db).all()
        kind, obj = self._resolve_entity_with_context(text)
        if kind in ("contact", "company", "lead", "deal") and obj is not None:
            qs = qs.filter(**{kind: obj})

        if "upcoming" in lower or "schedule" in lower:
            qs = qs.filter(status=Activity.Status.SCHEDULED, scheduled_at__gte=timezone.now())
            label = "Upcoming Scheduled Activities"
        elif "meeting" in lower:
            qs = qs.filter(activity_type=Activity.ActivityType.MEETING)
            label = "Meetings"
        elif "call" in lower:
            qs = qs.filter(activity_type=Activity.ActivityType.CALL)
            label = "Calls"
        elif "email" in lower:
            qs = qs.filter(activity_type=Activity.ActivityType.EMAIL)
            label = "Emails"
        elif "demo" in lower:
            qs = qs.filter(activity_type=Activity.ActivityType.DEMO)
            label = "Demos"
        else:
            label = "Recent Activities"

        is_last = "last" in lower or "latest" in lower
        if is_last:
            qs = qs.order_by("-created_at", "-id")
            label = f"Latest {label}" if label != "Recent Activities" else "Latest Activity"
            items = list(qs[:1])
        else:
            items = list(qs[:8])
        if not items:
            return {
                "intent": "list_activities",
                "reply": f"No **{label.lower()}** found.",
                "cards": [
                    {
                        "kind": "navigate",
                        "section": "activities",
                        "title": "Activities & Tasks",
                        "subtitle": "Log a call or meeting",
                        "badge": "View",
                    }
                ],
            }
        lines = [f"**{label} ({len(items)}):**"]
        for a in items:
            when = (a.scheduled_at or a.created_at).strftime("%Y-%m-%d %H:%M")
            lines.append(f"- **{a.subject}** (`{a.activity_type}` · {a.status} · {when})")
        return {
            "intent": "list_activities",
            "reply": "\n".join(lines),
            "cards": [
                {
                    "kind": "navigate",
                    "section": "activities",
                    "title": "Open Activities View",
                    "subtitle": f"{len(items)} items",
                    "badge": "Activities",
                }
            ],
        }

    def _handle_list_entities(self, lower: str) -> dict[str, Any]:
        if "compan" in lower or "account" in lower:
            rows = list(Company.objects.using(self.tenant_db).filter(is_archived=False)[:10])
            if not rows:
                return {"intent": "list_companies", "reply": "No companies exist yet."}
            lines = [f"**Companies ({len(rows)}):**"] + [
                f"- **{c.name}** ({c.domain or 'no domain'} · {c.industry or 'General'})"
                for c in rows
            ]
            return {
                "intent": "list_companies",
                "reply": "\n".join(lines),
                "cards": [_entity_card("company", c) for c in rows[:5]],
                "suggestions": [f"Check company {rows[0].name}", "Show me CRM summary"],
            }

        if "contact" in lower:
            qs = Contact.objects.using(self.tenant_db).filter(is_archived=False)
            comp = _fuzzy_match_record(
                list(Company.objects.using(self.tenant_db).filter(is_archived=False)),
                lambda c: c.name,
                lower,
            )
            if comp and ("at " in lower or "for " in lower or "from " in lower):
                qs = qs.filter(company_profile=comp)
            rows = list(qs[:10])
            if not rows:
                return {"intent": "list_contacts", "reply": "No matching contacts found."}
            lines = [f"**Contacts ({len(rows)}):**"] + [
                f"- **{c.first_name} {c.last_name}** ({c.email or 'no email'}"
                f" · {c.company or 'Independent'})"
                for c in rows
            ]
            first_full = f"{rows[0].first_name} {rows[0].last_name}".strip()
            return {
                "intent": "list_contacts",
                "reply": "\n".join(lines),
                "cards": [_entity_card("contact", c) for c in rows[:5]],
                "suggestions": [f"Check contact {first_full}", "Show me CRM summary"],
            }

        if "lead" in lower:
            qs = Lead.objects.using(self.tenant_db).all()
            if "hot" in lower:
                qs = qs.filter(score__gte=70).exclude(status=Lead.Status.CONVERTED)
            else:
                for st in Lead.Status.values:
                    if st in lower:
                        qs = qs.filter(status=st)
                        break
            rows = list(qs[:10])
            if not rows:
                return {"intent": "list_leads", "reply": "No leads match that criteria."}
            lines = [f"**Leads ({len(rows)}):**"] + [
                f"- **{r.first_name} {r.last_name}** (`{r.status}` · score {r.score}"
                f" · {r.company_name or 'Independent'})"
                for r in rows
            ]
            return {
                "intent": "list_leads",
                "reply": "\n".join(lines),
                "cards": [_entity_card("lead", r) for r in rows[:5]],
                "suggestions": [
                    f"Convert lead {rows[0].first_name} {rows[0].last_name}".strip(),
                    "Show me CRM summary",
                ],
            }

        stages = ensure_default_pipeline_stages(self.tenant_db)
        qs = Deal.objects.using(self.tenant_db).filter(is_archived=False).select_related("stage")
        if "won" in lower:
            qs = qs.filter(stage__stage_type=PipelineStage.StageType.WON)
        elif "lost" in lower:
            qs = qs.filter(stage__stage_type=PipelineStage.StageType.LOST)
        elif "open" in lower:
            qs = qs.filter(stage__stage_type=PipelineStage.StageType.OPEN)
        else:
            for st in stages:
                if st.name.lower() in lower or st.slug in lower:
                    qs = qs.filter(stage=st)
                    break

        rows = list(qs[:10])
        if not rows:
            return {"intent": "list_deals", "reply": "No deals match that criteria."}
        lines = [f"**Deals ({len(rows)}):**"] + [
            f"- **{d.title}** — {d.currency} {d.amount:,.2f} (`{d.stage.name}` · {d.probability}%)"
            for d in rows
        ]
        return {
            "intent": "list_deals",
            "reply": "\n".join(lines),
            "cards": [_entity_card("deal", d) for d in rows[:5]],
            "suggestions": [f"Check deal {rows[0].title}", "Show me CRM summary"],
        }

    def _handle_create_company(self, text: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("create companies")
        name = _extract_kv(text, ("company", "name"))
        if not name:
            name = (
                re.sub(r"^.*?\bcompany\b\s+", "", text, flags=re.IGNORECASE)
                .split(" domain")[0]
                .split(" industry")[0]
                .strip(" .,:;\"'")
            )
        if not name:
            return {
                "intent": "create_company_missing",
                "reply": (
                    "Please specify the company name, e.g.: "
                    '*\"Add company Acme Labs domain acmelabs.io industry SaaS\"*.'
                ),
            }
        domain = _extract_kv(text, ("domain",)).lower()
        industry = _extract_kv(text, ("industry",))
        revenue = _parse_money(text)

        if domain and Company.objects.using(self.tenant_db).filter(
            domain__iexact=domain, is_archived=False
        ).exists():
            return {
                "intent": "duplicate_company",
                "reply": f"A company with domain `{domain}` already exists.",
            }
        if Company.objects.using(self.tenant_db).filter(
            name__iexact=name, is_archived=False
        ).exists():
            return {
                "intent": "duplicate_company",
                "reply": f"A company named **{name}** already exists.",
            }

        try:
            enforce_crm_quota(self.tenant, "companies")
        except PermissionDenied as exc:
            return {"intent": "quota_exceeded", "reply": str(exc.detail)}

        company = Company.objects.using(self.tenant_db).create(
            name=name[:180],
            domain=domain[:255],
            industry=industry[:100],
            annual_revenue=revenue,
            owner_id=self.user.pk,
        )
        log_audit_event(
            tenant=self.tenant,
            action="crm.company.created",
            resource_type="company",
            resource_id=company.pk,
            actor=self.user,
            metadata={"name": company.name, "via": "chatbot"},
            request=self.request,
        )
        domain_note = f" (`{company.domain}`)" if company.domain else ""
        return {
            "intent": "create_company",
            "mutated": True,
            "reply": f"Created company **{company.name}**{domain_note}.",
            "cards": [_entity_card("company", company)],
        }

    def _handle_create_contact(self, text: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("create contacts")
        email = _extract_email(text)
        phone = _extract_phone(text)
        comp_name = _extract_kv(text, ("company", "at"))
        job_title = _extract_kv(text, ("title", "role"))

        raw_name = _extract_kv(text, ("contact", "name"))
        if not raw_name:
            cleaned = re.sub(r"^.*?\bcontact\b\s+", "", text, flags=re.IGNORECASE)
            if email:
                cleaned = cleaned.replace(email, "")
            raw_name = re.split(
                r"\s+(?:email|phone|company|at|role|title|lifecycle)\b",
                cleaned,
                flags=re.IGNORECASE,
            )[0].strip(" .,:;\"'")
        parts = [p for p in raw_name.split() if p]
        if not parts:
            return {
                "intent": "create_contact_missing",
                "reply": (
                    "Please provide a contact name, e.g.: "
                    '*\"Add contact Priya Sharma email priya@northwind.io '
                    'company Northwind Traders\"*.'
                ),
            }
        first_name = parts[0][:100]
        last_name = " ".join(parts[1:])[:100]

        crm_settings = ensure_crm_settings(self.tenant_db)
        if email and crm_settings.enable_duplicate_email_check:
            existing = (
                Contact.objects.using(self.tenant_db)
                .filter(email__iexact=email, is_archived=False)
                .first()
            )
            if existing:
                return {
                    "intent": "duplicate_contact",
                    "reply": (
                        f"Contact **{existing.first_name} {existing.last_name}** "
                        f"already uses `{email}`."
                    ),
                    "cards": [_entity_card("contact", existing)],
                }

        try:
            enforce_crm_quota(self.tenant, "contacts")
        except PermissionDenied as exc:
            return {"intent": "quota_exceeded", "reply": str(exc.detail)}

        company_obj = None
        if comp_name:
            company_obj = _fuzzy_match_record(
                list(Company.objects.using(self.tenant_db).filter(is_archived=False)),
                lambda c: c.name,
                comp_name,
            )

        contact = Contact.objects.using(self.tenant_db).create(
            first_name=first_name,
            last_name=last_name,
            email=email,
            phone=phone[:50],
            company=company_obj.name if company_obj else comp_name[:150],
            company_profile=company_obj,
            job_title=job_title[:120],
            owner_id=self.user.pk,
        )
        log_audit_event(
            tenant=self.tenant,
            action="contact.created",
            resource_type="contact",
            resource_id=contact.pk,
            actor=self.user,
            metadata={"name": str(contact), "via": "chatbot"},
            request=self.request,
        )
        full_name = f"{first_name} {last_name}".strip()
        comp_note = f" at **{contact.company}**" if contact.company else ""
        return {
            "intent": "create_contact",
            "mutated": True,
            "reply": f"Added contact **{full_name}**{comp_note}.",
            "cards": [_entity_card("contact", contact)],
        }

    def _handle_create_lead(self, text: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("create leads")
        email = _extract_email(text)
        phone = _extract_phone(text)
        comp_name = _extract_kv(text, ("from", "company"))
        est_value = _parse_money(text)
        score_m = re.search(r"\bscore\s*[:=]?\s*(\d{1,3})\b", text, re.IGNORECASE)
        score = min(100, max(0, int(score_m.group(1)))) if score_m else 50

        cleaned = re.sub(r"^.*?\blead\b\s+", "", text, flags=re.IGNORECASE)
        if email:
            cleaned = cleaned.replace(email, "")
        raw_name = re.split(
            r"\s+(?:from|company|email|phone|value|amount|worth|score|source|status)\b",
            cleaned,
            flags=re.IGNORECASE,
        )[0].strip(" .,:;\"'")
        parts = [p for p in raw_name.split() if p]
        if not parts:
            return {
                "intent": "create_lead_missing",
                "reply": (
                    "Please specify the lead's name, e.g.: "
                    '*\"Create lead Vikram Patel from Orbit Corp email vikram@orbit.io '
                    'score 85 value 12000\"*.'
                ),
            }

        try:
            enforce_crm_quota(self.tenant, "leads")
        except PermissionDenied as exc:
            return {"intent": "quota_exceeded", "reply": str(exc.detail)}

        source = Lead.Source.WEBSITE
        for src in Lead.Source.values:
            if src in text.lower():
                source = src
                break

        lead = Lead.objects.using(self.tenant_db).create(
            first_name=parts[0][:100],
            last_name=" ".join(parts[1:])[:100],
            email=email,
            phone=phone[:50],
            company_name=comp_name[:180],
            source=source,
            score=score,
            estimated_value=est_value,
            owner_id=self.user.pk,
            assigned_to_id=self.user.pk,
        )
        log_audit_event(
            tenant=self.tenant,
            action="crm.lead.created",
            resource_type="lead",
            resource_id=lead.pk,
            actor=self.user,
            metadata={"name": str(lead), "via": "chatbot"},
            request=self.request,
        )
        val_note = f", est. {lead.estimated_value}" if lead.estimated_value else ""
        return {
            "intent": "create_lead",
            "mutated": True,
            "reply": f"Created lead **{lead}** (score {lead.score}{val_note}).",
            "cards": [_entity_card("lead", lead)],
            "suggestions": [f"Convert lead {lead}"],
        }

    def _handle_create_deal(self, text: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("create deals")
        stages = ensure_default_pipeline_stages(self.tenant_db)
        amount = _parse_money(text) or Decimal("0.00")
        stage_name = _extract_kv(text, ("stage",))
        comp_hint = _extract_kv(text, ("for", "company"))

        cleaned = re.sub(r"^.*?\bdeal\b\s+", "", text, flags=re.IGNORECASE)
        title = re.split(
            r"\s+(?:for|company|amount|worth|value|stage|\$)\b|\s+\d[\d,]*[kKmM]\b",
            cleaned,
            flags=re.IGNORECASE,
        )[0].strip(" .,:;\"'")
        if not title:
            return {
                "intent": "create_deal_missing",
                "reply": (
                    "Please provide a deal title, e.g.: "
                    '*\"Create deal Cloud Migration for Apex FinTech Systems '
                    'amount 25000 stage Proposal\"*.'
                ),
            }

        target_stage = None
        if stage_name:
            target_stage = _fuzzy_match_record(stages, lambda s: s.name, stage_name)
        if not target_stage:
            target_stage = next(
                (s for s in stages if s.is_active and s.stage_type == PipelineStage.StageType.OPEN),
                stages[0],
            )

        company_obj = None
        if comp_hint:
            company_obj = _fuzzy_match_record(
                list(Company.objects.using(self.tenant_db).filter(is_archived=False)),
                lambda c: c.name,
                comp_hint,
            )

        try:
            enforce_crm_quota(self.tenant, "deals")
        except PermissionDenied as exc:
            return {"intent": "quota_exceeded", "reply": str(exc.detail)}

        cur = ensure_crm_settings(self.tenant_db).default_currency
        closed_types = {PipelineStage.StageType.WON, PipelineStage.StageType.LOST}
        deal = Deal.objects.using(self.tenant_db).create(
            title=title[:200],
            company=company_obj,
            stage=target_stage,
            amount=amount,
            currency=cur,
            probability=target_stage.probability,
            actual_close_date=(
                timezone.localdate() if target_stage.stage_type in closed_types else None
            ),
            owner_id=self.user.pk,
            assigned_to_id=self.user.pk,
        )
        log_audit_event(
            tenant=self.tenant,
            action="crm.deal.created",
            resource_type="deal",
            resource_id=deal.pk,
            actor=self.user,
            metadata={"title": deal.title, "amount": str(deal.amount), "via": "chatbot"},
            request=self.request,
        )
        return {
            "intent": "create_deal",
            "mutated": True,
            "reply": (
                f"Created deal **{deal.title}** for **{cur} {deal.amount:,.2f}** "
                f"in stage **{target_stage.name}** ({deal.probability}%)."
            ),
            "cards": [_entity_card("deal", deal)],
        }

    def _handle_move_deal(self, text: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("update deal stages")
        stages = ensure_default_pipeline_stages(self.tenant_db)
        deals = list(
            Deal.objects.using(self.tenant_db).filter(is_archived=False).select_related("stage")
        )
        if not deals:
            return {"intent": "move_deal_empty", "reply": "There are no active deals to move."}

        target_stage = None
        lower = text.lower()
        for s in stages:
            if s.name.lower() in lower or s.slug in lower:
                target_stage = s
                break
        if not target_stage:
            if "won" in lower:
                target_stage = next(
                    (s for s in stages if s.stage_type == PipelineStage.StageType.WON), None
                )
            elif "lost" in lower:
                target_stage = next(
                    (s for s in stages if s.stage_type == PipelineStage.StageType.LOST), None
                )
        if not target_stage:
            stage_hint = _extract_kv(text, ("to", "stage"))
            if stage_hint:
                target_stage = _fuzzy_match_record(stages, lambda s: s.name, stage_hint)
        if not target_stage:
            names = ", ".join(f"`{s.name}`" for s in stages if s.is_active)
            return {
                "intent": "move_deal_missing_stage",
                "reply": f"Which pipeline stage should I move it to? Available stages: {names}.",
            }

        deal_hint = re.sub(
            r"\b(move|change|mark|update|set|deal|to|stage|reason|closed won|closed lost|"
            r"this|that|it)\b",
            " ",
            text,
            flags=re.IGNORECASE,
        )
        deal_hint = re.sub(
            re.escape(target_stage.name), " ", deal_hint, flags=re.IGNORECASE
        ).strip()
        deal = _fuzzy_match_record(deals, lambda d: d.title, deal_hint) if deal_hint else None
        if not deal and _PRONOUN_RE.search(text):
            ctx_kind, ctx_obj = self._get_last_context_entity()
            if ctx_kind == "deal":
                deal = ctx_obj
        if not deal:
            return {
                "intent": "move_deal_not_found",
                "reply": (
                    "I couldn't identify which deal you mean. "
                    "Try naming the deal title explicitly."
                ),
                "cards": [_entity_card("deal", d) for d in deals[:4]],
            }

        reason = _extract_kv(text, ("reason",))
        updated = move_deal_stage_atomic(
            deal_id=deal.pk,
            stage_id=target_stage.pk,
            tenant=self.tenant,
            actor=self.user,
            lost_reason=reason,
            request=self.request,
        )
        return {
            "intent": "move_deal_stage",
            "mutated": True,
            "reply": (
                f"Moved deal **{updated.title}** to **{target_stage.name}** "
                f"({updated.probability}% probability)."
            ),
            "cards": [_entity_card("deal", updated)],
        }

    def _handle_convert_lead(self, text: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("convert leads")
        leads = list(Lead.objects.using(self.tenant_db).exclude(status=Lead.Status.CONVERTED))
        if not leads:
            return {
                "intent": "convert_lead_none",
                "reply": "All existing leads are already converted (or none exist).",
            }

        hint = re.sub(
            r"\b(convert|lead|please|the|this|that|him|her|it)\b",
            " ",
            text,
            flags=re.IGNORECASE,
        ).strip()
        lead = (
            _fuzzy_match_record(leads, lambda x: f"{x.first_name} {x.last_name}".strip(), hint)
            if hint
            else None
        )
        if not lead and _PRONOUN_RE.search(text):
            ctx_kind, ctx_obj = self._get_last_context_entity()
            if ctx_kind == "lead" and ctx_obj.status != Lead.Status.CONVERTED:
                lead = ctx_obj
        if not lead:
            return {
                "intent": "convert_lead_not_found",
                "reply": "Which lead should I convert? Select or name one below:",
                "cards": [_entity_card("lead", x) for x in leads[:4]],
            }

        res = convert_lead_atomic(
            lead_id=lead.pk,
            tenant=self.tenant,
            actor=self.user,
            options={"create_company": True, "create_deal": True},
            request=self.request,
        )
        contact = res["contact"]
        cards = [_entity_card("contact", contact)]
        if res["company"]:
            cards.append(_entity_card("company", res["company"]))
        if res["deal"]:
            cards.append(_entity_card("deal", res["deal"]))
        comp_txt = f", Company **{res['company'].name}**" if res["company"] else ""
        deal_txt = f", and Deal **{res['deal'].title}**" if res["deal"] else ""
        return {
            "intent": "convert_lead",
            "mutated": True,
            "reply": (
                f"Converted lead **{res['lead']}**! Created Contact "
                f"**{contact.first_name} {contact.last_name}**{comp_txt}{deal_txt}."
            ),
            "cards": cards,
        }

    def _handle_create_task(self, text: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("create tasks")
        priority = CRMTask.Priority.MEDIUM
        for p in CRMTask.Priority.values:
            if re.search(rf"\b{p}\b", text, re.IGNORECASE):
                priority = p
                break
        due_at = _parse_relative_datetime(text)
        reminder_at = due_at - timedelta(hours=1) if due_at else None

        prefix_pat = (
            r"^(?:please\s+)?(?:remind\s+me\s+to\s+|(?:add|create|new|make)\s+"
            r"(?:an?\s+)?(?:urgent|high|low|medium)?\s*task\s*[:\-]?\s*)"
        )
        title = re.sub(prefix_pat, "", text, flags=re.IGNORECASE).strip()
        due_pat = (
            r"\s+(?:due\s+(?:today|tomorrow|next week|20\d{2}-\d{2}-\d{2})"
            r"|today|tomorrow|next week)\b.*$"
        )
        title = re.sub(due_pat, "", title, flags=re.IGNORECASE).strip(" .,:;")
        if not title:
            return {
                "intent": "create_task_missing",
                "reply": (
                    "What should the task title be? "
                    'E.g., *\"Remind me to call Evelyn tomorrow\"*.'
                ),
            }

        kind, obj = self._resolve_entity_with_context(text)
        links = {kind: obj} if kind and obj else {}
        task = CRMTask.objects.using(self.tenant_db).create(
            title=title[:200],
            priority=priority,
            due_at=due_at,
            reminder_at=reminder_at,
            owner_id=self.user.pk,
            assigned_to_id=self.user.pk,
            **links,
        )
        log_audit_event(
            tenant=self.tenant,
            action="crm.task.created",
            resource_type="crm_task",
            resource_id=task.pk,
            actor=self.user,
            metadata={"title": task.title, "via": "chatbot"},
            request=self.request,
        )
        due_note = f", due {due_at.strftime('%Y-%m-%d %H:%M')}" if due_at else ""
        return {
            "intent": "create_task",
            "mutated": True,
            "reply": f"Created task **#{task.pk} {task.title}** (`{task.priority}`{due_note}).",
            "cards": [_entity_card("task", task)],
        }

    def _handle_complete_task(self, text: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("complete tasks")
        open_tasks = list(
            CRMTask.objects.using(self.tenant_db).exclude(
                status__in=[CRMTask.Status.COMPLETED, CRMTask.Status.CANCELED]
            )
        )
        if not open_tasks:
            return {
                "intent": "complete_task_none",
                "reply": "There are no open tasks left to complete!",
            }

        id_m = re.search(r"#?(\d+)\b", text)
        task = None
        if id_m:
            tid = int(id_m.group(1))
            task = next((t for t in open_tasks if t.pk == tid), None)
        if not task:
            hint = re.sub(r"\b(complete|finish|done|mark|task)\b", " ", text, flags=re.I).strip()
            task = _fuzzy_match_record(open_tasks, lambda t: t.title, hint)
        if not task:
            return {
                "intent": "complete_task_not_found",
                "reply": "Which open task should I complete? Here are your open tasks:",
                "cards": [_entity_card("task", t) for t in open_tasks[:4]],
            }

        task.status = CRMTask.Status.COMPLETED
        task.completed_at = timezone.now()
        task.save(using=self.tenant_db)
        log_audit_event(
            tenant=self.tenant,
            action="crm.task.completed",
            resource_type="crm_task",
            resource_id=task.pk,
            actor=self.user,
            metadata={"title": task.title, "via": "chatbot"},
            request=self.request,
        )
        return {
            "intent": "complete_task",
            "mutated": True,
            "reply": f"Marked task **#{task.pk} {task.title}** as **completed**.",
            "cards": [_entity_card("task", task)],
        }

    def _handle_log_activity(self, text: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("log activities")
        act_type = Activity.ActivityType.CALL
        lower = text.lower()
        for t in ("meeting", "email", "demo", "call"):
            if t in lower:
                act_type = t
                break
        if "follow" in lower:
            act_type = Activity.ActivityType.FOLLOW_UP

        is_sched = "schedule" in lower or _parse_relative_datetime(text) is not None
        status_val = Activity.Status.SCHEDULED if is_sched else Activity.Status.COMPLETED
        sched_at = _parse_relative_datetime(text) if is_sched else None
        completed_at = timezone.now() if status_val == Activity.Status.COMPLETED else None

        kind, obj = self._resolve_entity_with_context(text)
        if not kind or not obj:
            return {
                "intent": "log_activity_missing_entity",
                "reply": (
                    "Please mention which Contact, Company, Lead, or Deal this activity is for "
                    '(e.g. *\"Log call with Evelyn Vance: Renewal pricing\"*).'
                ),
            }

        subject = text.split(":", 1)[1].strip() if ":" in text else text.strip()
        activity = Activity.objects.using(self.tenant_db).create(
            activity_type=act_type,
            subject=subject[:200],
            status=status_val,
            scheduled_at=sched_at,
            completed_at=completed_at,
            owner_id=self.user.pk,
            assigned_to_id=self.user.pk,
            **{kind: obj},
        )
        if kind == "contact" and status_val == Activity.Status.COMPLETED:
            Contact.objects.using(self.tenant_db).filter(pk=obj.pk).update(
                last_contacted_at=completed_at
            )
        log_audit_event(
            tenant=self.tenant,
            action="crm.activity.created",
            resource_type="activity",
            resource_id=activity.pk,
            actor=self.user,
            metadata={"subject": activity.subject, "via": "chatbot"},
            request=self.request,
        )
        verb = "Scheduled" if is_sched else "Logged"
        return {
            "intent": "log_activity",
            "mutated": True,
            "reply": f"{verb} **{act_type}** activity: **{activity.subject}**.",
            "cards": [_entity_card(kind, obj)],
        }

    def _handle_add_note(self, text: str) -> dict[str, Any]:
        if self.is_viewer:
            return self._viewer_blocked("add notes")
        kind, obj = self._resolve_entity_with_context(text)
        if not kind or not obj:
            return {
                "intent": "add_note_missing_entity",
                "reply": (
                    "Tell me which Contact, Company, Lead, or Deal to attach the note to, "
                    'e.g.: *\"Add note on Northwind: Requested custom onboarding\"*.'
                ),
            }
        if ":" in text:
            content = text.split(":", 1)[1].strip()
        else:
            content = re.sub(
                r"^.*?\bnote\b\s+(?:on|for|about|to)?\s*", "", text, flags=re.IGNORECASE
            ).strip()
        if not content:
            return {
                "intent": "add_note_missing_text",
                "reply": (
                    "Include the note text after a colon (`:`), "
                    'e.g. *\"Add note on Evelyn: Approved Q4 rollout\"*.'
                ),
            }

        note = CRMNote.objects.using(self.tenant_db).create(
            content=content,
            is_pinned="pin" in text.lower(),
            author_id=self.user.pk,
            **{kind: obj},
        )
        log_audit_event(
            tenant=self.tenant,
            action="crm.note.created",
            resource_type="crm_note",
            resource_id=note.pk,
            actor=self.user,
            metadata={"via": "chatbot"},
            request=self.request,
        )
        return {
            "intent": "add_note",
            "mutated": True,
            "reply": f"Saved note on {kind} **{obj}**: *\"{note.content}\"*",
            "cards": [_entity_card(kind, obj)],
        }
