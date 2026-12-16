import hashlib
import math
from typing import Any

from django.core.cache import cache
from django.db import connections
from django.db.models import Q
from pydantic import BaseModel, Field
from rest_framework.exceptions import ValidationError

from apps.contacts.models import Contact
from apps.crm.models import Activity, Company, CRMChatMessage, CRMNote, Deal, Lead
from apps.crm_ai.gateway import AIServiceError, GeminiGateway, get_target_embedding_dim
from apps.crm_ai.models import AIExecutionLog, ConversationSummary, CustomerMemoryEntry
from apps.crm_ai.security import scrub_sensitive_error, wrap_untrusted_data
from apps.crm_ai.tracking import ensure_ai_settings


def check_pgvector_support(tenant_db: str) -> dict[str, Any]:
    """Inspect whether PostgreSQL pgvector extension is available/installed on tenant_db."""
    cache_key = f"crm_ai:pgvector_status:{tenant_db}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    conn = connections[tenant_db]
    vendor = conn.vendor
    result = {
        "vendor": vendor,
        "pgvector_available": False,
        "pgvector_installed": False,
        "search_backend": "python_cosine",
    }
    if vendor == "postgresql":
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector'), "
                    "EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
                )
                row = cursor.fetchone()
                if row:
                    result["pgvector_available"] = bool(row[0])
                    result["pgvector_installed"] = bool(row[1])
                    if result["pgvector_installed"]:
                        result["search_backend"] = "pgvector_ready_python_cosine"
        except Exception:
            pass
    cache.set(cache_key, result, timeout=300)
    return result


class _ContextualAnswerSchema(BaseModel):
    answer: str = Field(..., min_length=1)
    key_facts: list[str] = Field(default_factory=list)


class _ChatSummarySchema(BaseModel):
    summary: str = Field(..., min_length=1)
    key_facts: list[str] = Field(default_factory=list)


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Compute cosine similarity between two embedding vectors safely."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=False))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return float(dot / (norm_a * norm_b))


def _resolve_entity_fk(tenant_db: str, entity_type: str, entity_id: int) -> dict[str, Any]:
    links: dict[str, Any] = {"company": None, "contact": None, "lead": None, "deal": None}
    if entity_type == "company":
        obj = Company.objects.using(tenant_db).filter(pk=entity_id).first()
        if not obj:
            raise ValidationError({"entity_id": "Company not found."})
        links["company"] = obj
        links["label"] = obj.name
    elif entity_type == "contact":
        obj = Contact.objects.using(tenant_db).filter(pk=entity_id).first()
        if not obj:
            raise ValidationError({"entity_id": "Contact not found."})
        links["contact"] = obj
        links["company"] = obj.company_profile
        links["label"] = f"{obj.first_name} {obj.last_name}".strip() or obj.email
    elif entity_type == "lead":
        obj = Lead.objects.using(tenant_db).filter(pk=entity_id).first()
        if not obj:
            raise ValidationError({"entity_id": "Lead not found."})
        links["lead"] = obj
        links["label"] = f"{obj.first_name} {obj.last_name}".strip() or obj.email
    elif entity_type == "deal":
        obj = (
            Deal.objects.using(tenant_db)
            .filter(pk=entity_id)
            .select_related("company", "primary_contact")
            .first()
        )
        if not obj:
            raise ValidationError({"entity_id": "Deal not found."})
        links["deal"] = obj
        links["company"] = obj.company
        links["contact"] = obj.primary_contact
        links["label"] = obj.title
    else:
        raise ValidationError({"entity_type": "Unsupported entity_type."})
    return links


def index_memory_entry(
    tenant,
    *,
    entity_type: str,
    entity_id: int,
    source_type: str,
    title: str,
    content: str,
    source_id: int | None = None,
    summary: str = "",
    metadata: dict[str, Any] | None = None,
    user=None,
) -> CustomerMemoryEntry:
    """Index or update a semantic customer memory entry with a tenant-scoped embedding."""
    tenant_db = tenant.database_alias
    clean_content = (content or "").strip()
    if not clean_content:
        raise ValidationError({"content": "Memory content cannot be empty."})

    links = _resolve_entity_fk(tenant_db, entity_type, entity_id)
    content_hash = hashlib.sha256(f"{title}\n{clean_content}".encode()).hexdigest()

    if source_id is not None:
        existing = (
            CustomerMemoryEntry.objects.using(tenant_db)
            .filter(
                entity_type=entity_type,
                entity_id=entity_id,
                source_type=source_type,
                source_id=source_id,
            )
            .first()
        )
        if existing and existing.content_hash == content_hash and existing.embedding:
            return existing
    else:
        existing = None

    gateway = GeminiGateway(tenant, user=user)
    vec, emb_model = gateway.embed_text(
        f"{title}\n{clean_content}",
        entity_type=entity_type,
        entity_id=entity_id,
    )
    computed_summary = summary or clean_content[:240]

    defaults = {
        "company": links["company"],
        "contact": links["contact"],
        "lead": links["lead"],
        "deal": links["deal"],
        "content_hash": content_hash,
        "title": (title or "CRM Memory")[:200],
        "content": clean_content,
        "summary": computed_summary,
        "embedding": vec,
        "embedding_dim": len(vec),
        "embedding_model": emb_model,
        "metadata": metadata or {},
        "created_by_id": getattr(user, "pk", None),
    }

    if existing is not None:
        for k, v in defaults.items():
            setattr(existing, k, v)
        existing.save(using=tenant_db)
        return existing

    return CustomerMemoryEntry.objects.using(tenant_db).create(
        entity_type=entity_type,
        entity_id=entity_id,
        source_type=source_type,
        source_id=source_id,
        **defaults,
    )


def sync_entity_memory(
    tenant,
    entity_type: str,
    entity_id: int,
    *,
    user=None,
    limit: int = 25,
) -> list[CustomerMemoryEntry]:
    """Ingest notes and activities for an entity into the Customer Memory Engine."""
    tenant_db = tenant.database_alias
    _resolve_entity_fk(tenant_db, entity_type, entity_id)
    filter_kwargs = {entity_type: entity_id}

    indexed: list[CustomerMemoryEntry] = []
    for note in CRMNote.objects.using(tenant_db).filter(**filter_kwargs)[:limit]:
        indexed.append(
            index_memory_entry(
                tenant,
                entity_type=entity_type,
                entity_id=entity_id,
                source_type=CustomerMemoryEntry.SourceType.NOTE,
                source_id=note.pk,
                title=f"Note #{note.pk}",
                content=note.content,
                user=user,
            )
        )
    for act in Activity.objects.using(tenant_db).filter(**filter_kwargs)[:limit]:
        body = f"{act.subject}. {act.description} Outcome: {act.outcome}".strip()
        indexed.append(
            index_memory_entry(
                tenant,
                entity_type=entity_type,
                entity_id=entity_id,
                source_type=CustomerMemoryEntry.SourceType.ACTIVITY,
                source_id=act.pk,
                title=f"{act.get_activity_type_display()}: {act.subject}",
                content=body,
                metadata={"activity_type": act.activity_type, "status": act.status},
                user=user,
            )
        )
    return indexed


def semantic_search_memory(
    tenant,
    query: str,
    *,
    entity_type: str | None = None,
    entity_id: int | None = None,
    top_k: int = 5,
    min_score: float | None = None,
    user=None,
) -> list[dict[str, Any]]:
    """Perform tenant-isolated semantic search over CustomerMemoryEntry vectors."""
    clean_q = (query or "").strip()
    if not clean_q:
        raise ValidationError({"query": "Search query cannot be empty."})

    tenant_db = tenant.database_alias
    gateway = GeminiGateway(tenant, user=user)
    query_vec, _ = gateway.embed_text(
        clean_q,
        entity_type=entity_type or "",
        entity_id=entity_id,
        task_type="RETRIEVAL_QUERY",
    )

    qs = CustomerMemoryEntry.objects.using(tenant_db).all()
    if entity_type and entity_id:
        if entity_type == "company":
            qs = qs.filter(Q(company_id=entity_id) | Q(entity_type="company", entity_id=entity_id))
        elif entity_type == "contact":
            qs = qs.filter(Q(contact_id=entity_id) | Q(entity_type="contact", entity_id=entity_id))
        elif entity_type == "lead":
            qs = qs.filter(Q(lead_id=entity_id) | Q(entity_type="lead", entity_id=entity_id))
        elif entity_type == "deal":
            qs = qs.filter(Q(deal_id=entity_id) | Q(entity_type="deal", entity_id=entity_id))
    elif entity_type:
        qs = qs.filter(entity_type=entity_type)

    query_tokens = [tok for tok in clean_q.lower().split() if len(tok) >= 2]
    target_dim = len(query_vec)
    effective_min = min_score if min_score is not None else (0.65 if target_dim >= 256 else 0.15)
    scored: list[tuple[float, CustomerMemoryEntry, bool]] = []
    for entry in qs[:500]:
        entry_vec = entry.embedding or []
        dim_mismatch = bool(entry_vec) and len(entry_vec) != target_dim
        sim = 0.0 if dim_mismatch else cosine_similarity(query_vec, entry_vec)
        haystack = f"{entry.title} {entry.content}".lower()
        lexical_hits = sum(1 for tok in query_tokens if tok in haystack)
        lexical_boost = min(0.35, lexical_hits * 0.12)
        combined = round(sim + lexical_boost, 4)
        if combined >= effective_min:
            scored.append((combined, entry, dim_mismatch))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [
        {
            "id": entry.pk,
            "entity_type": entry.entity_type,
            "entity_id": entry.entity_id,
            "source_type": entry.source_type,
            "title": entry.title,
            "summary": entry.summary,
            "content": entry.content,
            "similarity_score": score,
            "embedding_dim": entry.embedding_dim,
            "dim_mismatch": dim_mismatch,
            "created_at": entry.created_at.isoformat(),
        }
        for score, entry, dim_mismatch in scored[: max(1, min(top_k, 20))]
    ]


def reindex_tenant_memories(
    tenant,
    *,
    only_mismatched: bool = True,
    batch_size: int = 50,
    dry_run: bool = False,
    user=None,
) -> dict[str, Any]:
    """Safely re-embed CustomerMemoryEntry rows to the active model/dimension without data loss."""
    tenant_db = tenant.database_alias
    ai_cfg = ensure_ai_settings(tenant_db)
    target_model = ai_cfg.embedding_model or "gemini-embedding-001"
    target_dim = get_target_embedding_dim()

    base_qs = CustomerMemoryEntry.objects.using(tenant_db).order_by("id")
    total_entries = base_qs.count()
    if only_mismatched:
        candidate_qs = base_qs.filter(
            ~Q(embedding_dim=target_dim) | ~Q(embedding_model=target_model) | Q(embedding=[])
        )
    else:
        candidate_qs = base_qs

    candidates_count = candidate_qs.count()
    batch = list(candidate_qs[: max(1, batch_size)])
    if dry_run:
        return {
            "dry_run": True,
            "tenant_slug": tenant.slug,
            "total_entries": total_entries,
            "candidates": candidates_count,
            "would_process": len(batch),
            "target_model": target_model,
            "target_dim": target_dim,
            "reindexed": 0,
            "failed": 0,
        }

    gateway = GeminiGateway(tenant, user=user)
    reindexed = 0
    failed = 0
    errors: list[str] = []
    for entry in batch:
        try:
            vec, used_model = gateway.embed_text(
                f"{entry.title}\n{entry.content}",
                entity_type=entry.entity_type,
                entity_id=entry.entity_id,
                task_type="RETRIEVAL_DOCUMENT",
            )
            if not vec:
                raise ValueError("Empty embedding vector returned.")
            entry.embedding = vec
            entry.embedding_dim = len(vec)
            entry.embedding_model = used_model
            entry.save(
                using=tenant_db,
                update_fields=["embedding", "embedding_dim", "embedding_model", "updated_at"],
            )
            reindexed += 1
        except (AIServiceError, ValueError, Exception) as exc:
            failed += 1
            if len(errors) < 5:
                errors.append(f"entry#{entry.pk}: {scrub_sensitive_error(str(exc))}")

    return {
        "dry_run": False,
        "tenant_slug": tenant.slug,
        "total_entries": total_entries,
        "candidates": candidates_count,
        "processed": len(batch),
        "reindexed": reindexed,
        "failed": failed,
        "target_model": target_model,
        "target_dim": target_dim,
        "errors": errors,
    }


def get_entity_memory_context(
    tenant,
    entity_type: str,
    entity_id: int,
    *,
    query: str = "",
    user=None,
) -> dict[str, Any]:
    """Assemble customer history, memories, and optional contextual AI answer."""
    tenant_db = tenant.database_alias
    links = _resolve_entity_fk(tenant_db, entity_type, entity_id)
    memories = list(
        CustomerMemoryEntry.objects.using(tenant_db)
        .filter(**{entity_type: entity_id})
        .order_by("-created_at")[:15]
    )
    if not memories:
        memories = list(
            CustomerMemoryEntry.objects.using(tenant_db)
            .filter(entity_type=entity_type, entity_id=entity_id)
            .order_by("-created_at")[:15]
        )

    matches = (
        semantic_search_memory(
            tenant, query, entity_type=entity_type, entity_id=entity_id, top_k=5, user=user
        )
        if query
        else [
            {
                "id": m.pk,
                "entity_type": m.entity_type,
                "entity_id": m.entity_id,
                "source_type": m.source_type,
                "title": m.title,
                "summary": m.summary,
                "content": m.content,
                "similarity_score": 1.0,
                "created_at": m.created_at.isoformat(),
            }
            for m in memories[:5]
        ]
    )

    contextual_answer = None
    key_facts: list[str] = []
    if query:
        if not matches:
            return {
                "entity_type": entity_type,
                "entity_id": entity_id,
                "entity_label": links["label"],
                "total_memories": len(memories),
                "matches": [],
                "contextual_answer": (
                    f"No relevant historical memories found for {links['label']} "
                    f"matching '{query}'."
                ),
                "key_facts": [],
            }
        ai_cfg = ensure_ai_settings(tenant_db)
        gateway = GeminiGateway(tenant, user=user)
        snippets = [{"title": m["title"], "content": m["content"]} for m in matches]
        fallback_answer = (
            f"Based on {len(matches)} memory record(s) for {links['label']}: "
            + (matches[0]["summary"] if matches else "No prior memories recorded yet.")
        )
        res = gateway.generate_structured(
            feature=AIExecutionLog.Feature.MEMORY,
            system_prompt=(
                "Answer the user's question strictly from the provided customer memory snippets. "
                "Do not fabricate facts not present in the context."
            ),
            user_prompt=wrap_untrusted_data(
                {"question": query, "entity": links["label"], "memories": snippets},
                redact=ai_cfg.redact_pii_before_llm,
            ),
            response_schema=_ContextualAnswerSchema,
            entity_type=entity_type,
            entity_id=entity_id,
            mock_builder=lambda: {
                "answer": fallback_answer,
                "key_facts": [m["title"] for m in matches[:3]],
            },
        )
        contextual_answer = res.data["answer"]
        key_facts = res.data["key_facts"]

    return {
        "entity_type": entity_type,
        "entity_id": entity_id,
        "entity_label": links["label"],
        "total_memories": len(memories),
        "matches": matches,
        "contextual_answer": contextual_answer,
        "key_facts": key_facts,
    }


def summarize_user_chat_history(
    tenant,
    user,
    *,
    entity_type: str = "",
    entity_id: int | None = None,
) -> ConversationSummary:
    """Summarize the user's recent CRM copilot messages into persistent ConversationSummary."""
    tenant_db = tenant.database_alias
    msgs = list(
        CRMChatMessage.objects.using(tenant_db)
        .filter(user_id=user.pk)
        .order_by("-created_at", "-id")[:30]
    )
    msgs.reverse()
    if not msgs:
        raise ValidationError({"messages": "No chat messages available to summarize."})

    ai_cfg = ensure_ai_settings(tenant_db)
    gateway = GeminiGateway(tenant, user=user)
    transcript = [{"role": m.role, "content": m.content[:400]} for m in msgs]
    fallback_summary = (
        f"Conversation with {len(msgs)} messages covering: "
        + "; ".join(m.content[:80] for m in msgs[-3:])
    )
    res = gateway.generate_structured(
        feature=AIExecutionLog.Feature.MEMORY,
        system_prompt=(
            "Summarize this CRM assistant conversation into a concise recap and bullet key facts."
        ),
        user_prompt=wrap_untrusted_data(transcript, redact=ai_cfg.redact_pii_before_llm),
        response_schema=_ChatSummarySchema,
        entity_type=entity_type,
        entity_id=entity_id,
        mock_builder=lambda: {
            "summary": fallback_summary,
            "key_facts": [m.content[:100] for m in msgs if m.role == CRMChatMessage.Role.USER][-3:],
        },
    )

    summary_obj = ConversationSummary.objects.using(tenant_db).create(
        user_id=user.pk,
        entity_type=entity_type,
        entity_id=entity_id,
        summary_text=res.data["summary"],
        key_facts=res.data["key_facts"],
        message_count=len(msgs),
        last_message_id=msgs[-1].pk,
    )
    if entity_type and entity_id:
        index_memory_entry(
            tenant,
            entity_type=entity_type,
            entity_id=entity_id,
            source_type=CustomerMemoryEntry.SourceType.CHAT,
            source_id=summary_obj.pk,
            title="Copilot Conversation Summary",
            content=summary_obj.summary_text,
            metadata={"key_facts": summary_obj.key_facts},
            user=user,
        )
    return summary_obj
